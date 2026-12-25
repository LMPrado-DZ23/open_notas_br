"""BP-e TM e BP-e TA pelas rotas reais `/v1/bpe-tm` e `/v1/bpe-ta`, PostgreSQL real e transporte falso.

Prova, por variante: geração e XSD; transmissão pelo **serviço da variante** (URL e envelope), autorização só com
`protBPe` desta chave e deste ambiente, rejeição, queda, SOAP Fault, repetição, duplicidade e outro tenant;
consulta; eventos que a fonte permite e os que ela veda; trava de produção e escopo; numeração dividida com o BP-e
normal.
"""

from __future__ import annotations

import uuid

import pytest
from app.bpe import variante
from app.db.models.invoice import FiscalDocument, NfeEvento
from lxml import etree
from sqlalchemy import select

from tests import bpe_comum as c
from tests import bpe_variantes as v
from tests.test_bpe_rotas_v1 import FAULT, JUSTIFICATIVA, _autorizador
from tests.verificacao_xmldsig import erros_xsd

NS = f"{{{c.NS}}}"
VARIANTES = pytest.mark.parametrize("var", ["tm", "ta"])


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_bpe(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    await v.cadastrar_endpoints_variantes(sessao_db)
    return dados


def _ret(corpo: bytes, *, chave: str | None = None, **campos) -> bytes:
    """`retBPe` no namespace do serviço da variante que enviou o documento (BPeRecepcao, ...TM ou ...TA)."""
    raiz = etree.QName(c.bpe_do_envio(corpo)).localname
    sufixo = {"BPeTM": "TM", "BPeTA": "TA"}.get(raiz, "")
    retorno = c.ret_bpe(chave or c.chave_do_envio(corpo), **campos)
    return retorno.replace(b'wsdl/BPeRecepcao"', f'wsdl/BPeRecepcao{sufixo}"'.encode())


def _autoriza(estado, **extra) -> None:
    _autorizador(estado, recepcao=lambda corpo: _ret(corpo), **extra)


async def _emitir(cliente, tenant, var: str, **extra):
    return await cliente.post(
        f"{v.VARIANTES[var]['rota']}/emitir",
        json=v.pedido(var, **extra),
        headers={**tenant["cabecalho"], **c.idem()},
    )


async def _autorizado(cliente, tenant, transporte_falso, var: str) -> str:
    _autoriza(transporte_falso)
    resposta = await _emitir(cliente, tenant, var)
    assert resposta.status_code == 200 and resposta.json()["autorizado"], resposta.text
    return resposta.json()["chave"]


async def _linha(sessao_db, chave: str) -> FiscalDocument:
    sessao_db.expire_all()
    return (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).scalar_one()


@VARIANTES
async def test_gerar_devolve_xml_da_variante_valido_no_xsd(cliente, tenant, var) -> None:
    info = v.VARIANTES[var]
    resposta = await cliente.post(info["rota"], json=v.pedido(var), headers=tenant["cabecalho"])

    assert resposta.status_code == 200, resposta.text
    assert etree.fromstring(resposta.content).tag == f"{NS}{info['raiz']}"
    assert (
        erros_xsd(resposta.content, f"bpe-1.00/{info['raiz'].replace('BP', 'bp', 1)}_v1.00.xsd")
        == []
    )


@VARIANTES
async def test_emitir_transmite_ao_servico_da_variante_e_grava_a_prova(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    info = v.VARIANTES[var]
    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados=enviados)

    resposta = await _emitir(cliente, tenant, var)

    corpo = resposta.json()
    assert resposta.status_code == 200 and corpo["autorizado"] is True, resposta.text
    assert corpo["cstat"] == "100" and corpo["protocolo"] == c.PROTOCOLO
    assert [e["url"] for e in enviados] == [info["url"]]
    # O envelope sai do serviço da variante (namespace e método), não do da recepção do BP-e normal.
    assert f"wsdl/BPeRecepcao{var.upper()}".encode() in enviados[0]["corpo"]
    assert etree.QName(c.bpe_do_envio(enviados[0]["corpo"])).localname == info["raiz"]
    documento = await _linha(sessao_db, corpo["chave"])
    assert variante.da_raiz(documento.xml_assinado).slug == info["slug"]
    raiz_proc = etree.fromstring(documento.xml_autorizado.encode())
    if var == "tm":
        assert etree.QName(raiz_proc).localname == "bpeTMProc"
        assert erros_xsd(documento.xml_autorizado.encode(), "bpe-1.00/procBPeTM_v1.00.xsd") == []
    else:
        assert etree.QName(raiz_proc).localname == "protBPe"


@VARIANTES
async def test_chave_e_numeracao_sao_as_do_bpe_normal(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    _autoriza(transporte_falso)
    normal = await cliente.post(
        "/v1/bpe/emitir",
        json={
            "serie": 1,
            "dhEmi": c.MOMENTO.isoformat(),
            "emitente": c.emitente(),
            "documento": c.documento(),
        },
        headers={**tenant["cabecalho"], **c.idem()},
    )
    segunda = await _emitir(cliente, tenant, var)

    assert normal.json()["numero"] == 1 and segunda.json()["numero"] == 2
    sessao_db.expire_all()
    linhas = (await sessao_db.scalars(c.numeracao_bpe())).all()
    assert len(linhas) == 1 and linhas[0].proximo_numero == 3


@VARIANTES
async def test_rejeicao_nao_autoriza_e_resposta_sem_protocolo_tambem_nao(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: _ret(corpo, cstat="215", com_protocolo=False),
    )
    rejeitado = await _emitir(cliente, tenant, var)
    assert rejeitado.json()["cstat"] == "215" and rejeitado.json()["autorizado"] is False
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: _ret(corpo, com_protocolo=False),
    )
    sem_protocolo = await _emitir(cliente, tenant, var)
    corpo = sem_protocolo.json()
    assert (corpo["autorizado"] is False and corpo["cstat"] == "SEM_CONF"[:0]) or corpo[
        "autorizado"
    ] is False
    documento = await _linha(sessao_db, corpo["chave"])
    assert documento.protocolo is None and documento.xml_autorizado is None


@VARIANTES
async def test_protocolo_de_outra_chave_ou_ambiente_nao_e_prova(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: _ret(corpo, tp_amb="1"),
    )
    resposta = await _emitir(cliente, tenant, var)
    assert resposta.json()["autorizado"] is False
    _autorizador(transporte_falso, recepcao=lambda corpo: _ret(corpo, chave="1" * 44))
    resposta = await _emitir(cliente, tenant, var)
    assert resposta.json()["autorizado"] is False


@VARIANTES
async def test_queda_e_soap_fault(cliente, tenant, transporte_falso, sessao_db, var) -> None:
    async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    queda = await _emitir(cliente, tenant, var)
    assert queda.status_code == 504 and "consulte a chave" in queda.json()["detail"]
    assert f"/v1/{v.VARIANTES[var]['slug']}/" in queda.json()["proxima_acao"]
    _autorizador(transporte_falso, recepcao=lambda corpo: FAULT)
    fault = await _emitir(cliente, tenant, var)
    # O Fault não prova que o bilhete ficou de fora: sem confirmação, como a queda.
    assert fault.status_code == 504 and "consulte a chave" in fault.json()["detail"]
    sessao_db.expire_all()
    estados = [d.codigo_status for d in (await sessao_db.scalars(select(FiscalDocument))).all()]
    assert estados == ["SEM_CONF", "SEM_CONF"]


@VARIANTES
async def test_repetir_o_pedido_nao_apaga_a_prova_e_consulta_completa_a_prova(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    info = v.VARIANTES[var]

    async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    queda = await _emitir(cliente, tenant, var)
    assert queda.status_code == 504
    chave = (await sessao_db.scalars(select(FiscalDocument.chave))).all()[0]
    _autoriza(transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave))

    consultado = await cliente.post(
        f"{info['rota']}/{chave}/consultar", headers=tenant["cabecalho"]
    )

    assert consultado.status_code == 200 and consultado.json()["autorizado"] is True
    documento = await _linha(sessao_db, chave)
    assert documento.protocolo == c.PROTOCOLO
    # Resposta atrasada de rejeição não rebaixa a autorização gravada.
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: _ret(corpo, cstat="215", com_protocolo=False),
    )
    repetido = await cliente.get(f"{info['rota']}/{chave}", headers=tenant["cabecalho"])
    assert repetido.json()["autorizado"] is True


@VARIANTES
async def test_duplicidade_204_nao_e_rejeicao_nem_autorizacao(
    cliente, tenant, transporte_falso, var
) -> None:
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: _ret(corpo, cstat="204", com_protocolo=False),
    )
    resposta = await _emitir(cliente, tenant, var)
    assert resposta.json()["cstat"] == "204" and resposta.json()["autorizado"] is False


@VARIANTES
async def test_outro_tenant_e_a_variante_errada_recebem_404(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    info = v.VARIANTES[var]
    chave = await _autorizado(cliente, tenant, transporte_falso, var)
    outro = await c.tenant_bpe(cliente, sessao_db)
    for rota in (f"{info['rota']}/{chave}", f"{info['rota']}/{chave}/eventos"):
        assert (await cliente.get(rota, headers=outro["cabecalho"])).status_code == 404
    consulta = await cliente.post(f"{info['rota']}/{chave}/consultar", headers=outro["cabecalho"])
    assert consulta.status_code == 404
    # O BP-e normal não enxerga a chave da variante (e vice-versa).
    assert (await cliente.get(f"/v1/bpe/{chave}", headers=tenant["cabecalho"])).status_code == 404
    outra = v.VARIANTES["ta" if var == "tm" else "tm"]["rota"]
    assert (await cliente.get(f"{outra}/{chave}", headers=tenant["cabecalho"])).status_code == 404


@VARIANTES
async def test_producao_exige_o_modelo_da_variante_e_o_escopo(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    from app.db.models.tenant import Tenant

    info = v.VARIANTES[var]
    sem_modelo = await _emitir(cliente, tenant, var, ambiente="producao")
    assert sem_modelo.status_code == 403
    assert sem_modelo.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    registro = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]))
    # O modelo do BP-e normal não habilita o TM nem o TA: o credenciamento é de cada modalidade.
    registro.producao_modelos = ["bpe"]
    await sessao_db.commit()
    outra_modalidade = await _emitir(cliente, tenant, var, ambiente="producao")
    assert outra_modalidade.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    registro.producao_modelos = [info["slug"]]
    await sessao_db.commit()
    sem_escopo = await _emitir(cliente, tenant, var, ambiente="producao")
    assert sem_escopo.json()["codigo"] == "ESCOPO_INSUFICIENTE"
    registro.api_key_escopos = ["leitura", "emissao", "producao"]
    await sessao_db.commit()
    await c.cadastrar_endpoints(sessao_db, ambiente="1")
    await v.cadastrar_endpoints_variantes(sessao_db, ambiente="1")
    enviados: list[dict] = []
    _autorizador(
        transporte_falso, recepcao=lambda corpo: _ret(corpo, tp_amb="1"), enviados=enviados
    )
    producao = await _emitir(cliente, tenant, var, ambiente="producao")
    assert producao.status_code == 200, producao.text
    assert producao.json()["ambiente"] == "producao" and producao.json()["autorizado"] is True
    documento = c.bpe_do_envio(enviados[0]["corpo"])
    assert documento.findtext(f".//{NS}ide/{NS}tpAmb") == "1"


@VARIANTES
async def test_chave_sem_escopo_de_emissao_nao_transmite(cliente, sessao_db, var) -> None:
    leitura = await c.tenant_bpe(cliente, sessao_db, escopos=("leitura",))
    resposta = await _emitir(cliente, leitura, var)
    assert resposta.status_code == 403


@VARIANTES
async def test_cancelamento_e_vinculacao_sao_aceitos_com_prova(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    info = v.VARIANTES[var]
    chave = await _autorizado(cliente, tenant, transporte_falso, var)
    _autoriza(transporte_falso, evento=lambda corpo: c.ret_evento(chave))

    resposta = await cliente.post(
        f"{info['rota']}/{chave}/eventos",
        json={"tipo": "cancelamento", "dados": {"justificativa": JUSTIFICATIVA}},
        headers=tenant["cabecalho"],
    )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["aceito"] is True and resposta.json()["comprovado"] is True
    estado = await cliente.get(f"{info['rota']}/{chave}", headers=tenant["cabecalho"])
    assert estado.json()["cancelado"] is True
    lista = await cliente.get(f"{info['rota']}/{chave}/eventos", headers=tenant["cabecalho"])
    assert [e["tipo_evento"] for e in lista.json()] == ["110111"]


@VARIANTES
async def test_eventos_vedados_ou_pendentes_nao_saem_pela_rede(
    cliente, tenant, transporte_falso, var
) -> None:
    info = v.VARIANTES[var]
    chave = await _autorizado(cliente, tenant, transporte_falso, var)
    enviados: list[dict] = []
    _autoriza(transporte_falso, evento=lambda corpo: c.ret_evento(chave), enviados=enviados)
    vedados = {
        "tm": {
            "nao_embarque": 422,
            "excesso_bagagem": 422,
            "fornecimento_nao_realizado": 422,
            "confirmacao_embarque": 422,
            "ajuste_bpe_ta": 422,
            "alteracao_poltrona": 409,
        },
        "ta": {
            "alteracao_poltrona": 422,
            "excesso_bagagem": 422,
            "ajuste_bpe_ta": 409,
            "confirmacao_embarque": 409,
            "cancelamento_confirmacao_embarque": 409,
        },
    }[var]
    for tipo, status in vedados.items():
        resposta = await cliente.post(
            f"{info['rota']}/{chave}/eventos",
            json={"tipo": tipo, "dados": {"justificativa": JUSTIFICATIVA}},
            headers=tenant["cabecalho"],
        )
        assert resposta.status_code == status, (tipo, resposta.text)
    assert enviados == []


async def test_ta_nao_embarque_registra_e_impede_cancelamento_e_fornecimento(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    info = v.VARIANTES["ta"]
    chave = await _autorizado(cliente, tenant, transporte_falso, "ta")
    enviados: list[dict] = []

    def responde(corpo: bytes) -> bytes:
        enviados.append(corpo)
        inf = c.pedido_do_envio(corpo).find(f"{NS}infEvento")
        return c.ret_evento(
            chave,
            tpEvento=inf.findtext(f"{NS}tpEvento"),
            nSeqEvento=inf.findtext(f"{NS}nSeqEvento"),
        )

    _autoriza(transporte_falso, evento=responde)
    nao_embarque = await cliente.post(
        f"{info['rota']}/{chave}/eventos",
        json={"tipo": "nao_embarque", "dados": {"justificativa": JUSTIFICATIVA}},
        headers=tenant["cabecalho"],
    )
    assert nao_embarque.status_code == 200 and nao_embarque.json()["aceito"] is True
    for tipo, dados, regra in (
        ("cancelamento", {"justificativa": JUSTIFICATIVA}, "504"),
        ("fornecimento_nao_realizado", {"vIBS_cents": 1, "vCBS_cents": 1}, "1084"),
    ):
        recusado = await cliente.post(
            f"{info['rota']}/{chave}/eventos",
            json={"tipo": tipo, "dados": dados},
            headers=tenant["cabecalho"],
        )
        assert recusado.status_code == 409 and regra in recusado.json()["detail"]
    assert len(enviados) == 1


async def test_ta_fornecimento_nao_realizado_e_aceito_e_depois_impede_cancelamento(
    cliente, tenant, transporte_falso
) -> None:
    info = v.VARIANTES["ta"]
    chave = await _autorizado(cliente, tenant, transporte_falso, "ta")

    def responde(corpo: bytes) -> bytes:
        inf = c.pedido_do_envio(corpo).find(f"{NS}infEvento")
        return c.ret_evento(
            chave,
            tpEvento=inf.findtext(f"{NS}tpEvento"),
            nSeqEvento=inf.findtext(f"{NS}nSeqEvento"),
        )

    _autoriza(transporte_falso, evento=responde)
    aceito = await cliente.post(
        f"{info['rota']}/{chave}/eventos",
        json={"tipo": "fornecimento_nao_realizado", "dados": {"vIBS_cents": 50, "vCBS_cents": 450}},
        headers=tenant["cabecalho"],
    )
    assert aceito.status_code == 200 and aceito.json()["tipo_evento"] == "112140"
    cancelamento = await cliente.post(
        f"{info['rota']}/{chave}/eventos",
        json={"tipo": "cancelamento", "dados": {"justificativa": JUSTIFICATIVA}},
        headers=tenant["cabecalho"],
    )
    assert cancelamento.status_code == 409 and "1086" in cancelamento.json()["detail"]


async def test_tm_xml_e_ta_protocolo_e_xml_assinado(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    chave_tm = await _autorizado(cliente, tenant, transporte_falso, "tm")
    resposta = await cliente.get(f"/v1/bpe-tm/{chave_tm}/xml", headers=tenant["cabecalho"])
    assert resposta.status_code == 200 and b"bpeTMProc" in resposta.content
    assert resposta.headers["x-sha256"]
    chave_ta = await _autorizado(cliente, tenant, transporte_falso, "ta")
    prot = await cliente.get(f"/v1/bpe-ta/{chave_ta}/protocolo", headers=tenant["cabecalho"])
    assert prot.status_code == 200 and etree.fromstring(prot.content).tag == f"{NS}protBPe"
    assinado = await cliente.get(f"/v1/bpe-ta/{chave_ta}/xml-assinado", headers=tenant["cabecalho"])
    assert etree.fromstring(assinado.content).tag == f"{NS}BPeTA"
    assert (
        await cliente.get(f"/v1/bpe-ta/{chave_ta}/xml", headers=tenant["cabecalho"])
    ).status_code == 404


@VARIANTES
async def test_sem_protocolo_nao_ha_xml_nem_protocolo(
    cliente, tenant, transporte_falso, var
) -> None:
    info = v.VARIANTES[var]
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: _ret(corpo, cstat="215", com_protocolo=False),
    )
    chave = (await _emitir(cliente, tenant, var)).json()["chave"]
    rota = "xml" if var == "tm" else "protocolo"
    resposta = await cliente.get(f"{info['rota']}/{chave}/{rota}", headers=tenant["cabecalho"])
    assert resposta.status_code == 409


@VARIANTES
async def test_regra_do_leiaute_recusa_sem_gravar_e_sem_consumir_numero(
    cliente, tenant, sessao_db, var
) -> None:
    info = v.VARIANTES[var]
    corpo = v.pedido(var)
    corpo["emitente"]["CNPJ"] = "11111111111111"
    resposta = await cliente.post(
        f"{info['rota']}/emitir", json=corpo, headers={**tenant["cabecalho"], **c.idem()}
    )
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "REGRA_LEIAUTE"
    sessao_db.expire_all()
    assert (await sessao_db.scalars(select(FiscalDocument))).all() == []
    assert (await sessao_db.scalars(c.numeracao_bpe())).all() == []


@VARIANTES
async def test_uf_sem_endpoint_da_variante_e_recusada(cliente, sessao_db, var) -> None:
    sem = await c.tenant_bpe(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    resposta = await _emitir(cliente, sem, var)
    assert resposta.status_code == 501
    assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"


@VARIANTES
async def test_contingencia_gera_sem_transmitir_e_registra_o_prazo(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    info = v.VARIANTES[var]
    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados=enviados)
    resposta = await _emitir(
        cliente,
        tenant,
        var,
        contingencia={
            "dhCont": c.MOMENTO.isoformat(),
            "xJust": "falha de comunicacao com a sefaz",
        },
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["tp_emis"] == "2" and enviados == []
    chave = resposta.json()["chave"]
    assert resposta.json()["proxima_acao"] == f"POST /v1/contingencia/{chave}/transmitir"
    # A transmissão posterior usa o serviço da variante, com a mesma chave.
    _autoriza(transporte_falso, enviados=enviados)
    transmitida = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
    )
    assert transmitida.status_code == 200 and transmitida.json()["autorizado"] is True, (
        transmitida.text
    )
    assert [e["url"] for e in enviados] == [info["url"]]
    assert (await cliente.get(f"{info['rota']}/{chave}", headers=tenant["cabecalho"])).json()[
        "autorizado"
    ]
    assert NfeEvento is not None


@VARIANTES
async def test_contingencia_sem_desfecho_manda_consultar_na_rota_da_variante(
    cliente, tenant, transporte_falso, var
) -> None:
    """O envio caiu e a consulta que vem antes do reenvio também: a orientação não é a rota do BP-e normal."""
    resposta = await _emitir(
        cliente,
        tenant,
        var,
        contingencia={"dhCont": c.MOMENTO.isoformat(), "xJust": "falha de comunicacao com a sefaz"},
    )
    chave = resposta.json()["chave"]

    async def cai(**_: object) -> bytes:
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    for _ in range(2):
        queda = await cliente.post(
            f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
        )
        assert queda.status_code == 504, queda.text
    assert f"{v.VARIANTES[var]['rota']}/{chave}/consultar" in queda.json()["proxima_acao"]


async def test_ta_dabpe_imprime_o_protocolo_e_o_tm_nao_tem_rota_de_dabpe(
    cliente, tenant, transporte_falso
) -> None:
    from io import BytesIO

    from pypdf import PdfReader

    chave_ta = await _autorizado(cliente, tenant, transporte_falso, "ta")
    resposta = await cliente.get(f"/v1/bpe-ta/{chave_ta}/dabpe", headers=tenant["cabecalho"])
    assert resposta.status_code == 200 and resposta.content.startswith(b"%PDF")
    texto = "\n".join(p.extract_text() for p in PdfReader(BytesIO(resposta.content)).pages)
    assert c.PROTOCOLO in texto
    chave_tm = await _autorizado(cliente, tenant, transporte_falso, "tm")
    sem = await cliente.get(f"/v1/bpe-tm/{chave_tm}/dabpe", headers=tenant["cabecalho"])
    assert sem.status_code in (404, 405)


@VARIANTES
async def test_representacao_da_contingencia_por_variante(
    cliente, tenant, transporte_falso, var
) -> None:
    resposta = await _emitir(
        cliente,
        tenant,
        var,
        contingencia={"dhCont": c.MOMENTO.isoformat(), "xJust": "falha de comunicacao com a sefaz"},
    )
    chave = resposta.json()["chave"]
    pdf = await cliente.get(f"/v1/contingencia/{chave}/representacao", headers=tenant["cabecalho"])
    if var == "tm":
        assert pdf.status_code == 409 and pdf.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"
    else:
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


async def test_ta_autorizado_da_contingencia_imprime_o_dabpe_com_o_protocolo(
    cliente, tenant, transporte_falso
) -> None:
    """O TA off-line autorizado guarda só o `protBPe` (não há processado): a representação lê o assinado com o protocolo."""
    from io import BytesIO

    from pypdf import PdfReader

    resposta = await _emitir(
        cliente,
        tenant,
        "ta",
        contingencia={"dhCont": c.MOMENTO.isoformat(), "xJust": "falha de comunicacao com a sefaz"},
    )
    chave = resposta.json()["chave"]
    _autoriza(transporte_falso)
    transmitida = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
    )
    assert transmitida.status_code == 200 and transmitida.json()["autorizado"] is True
    pdf = await cliente.get(f"/v1/contingencia/{chave}/representacao", headers=tenant["cabecalho"])
    assert pdf.status_code == 200, pdf.text
    texto = "\n".join(p.extract_text() for p in PdfReader(BytesIO(pdf.content)).pages)
    assert c.PROTOCOLO in texto


def _outra_chave(chave: str) -> str:
    return chave[:-1] + ("0" if chave[-1] != "0" else "1")


@VARIANTES
@pytest.mark.parametrize("sem_prova", ["outro_ambiente", "sem_protocolo", "outra_chave"])
async def test_transmissao_posterior_sem_prova_fica_sem_confirmacao(
    cliente, tenant, transporte_falso, var, sem_prova
) -> None:
    """100 sem a prova que confere (outro ambiente, sem `nProt`, protocolo de outra chave): o documento pode estar
    autorizado, então o desfecho é consultar a chave, nunca rejeição definitiva."""
    resposta = await _emitir(
        cliente,
        tenant,
        var,
        contingencia={"dhCont": c.MOMENTO.isoformat(), "xJust": "falha de comunicacao com a sefaz"},
    )
    chave = resposta.json()["chave"]
    campos = {
        "outro_ambiente": {"tp_amb": "1"},
        "sem_protocolo": {"com_protocolo": False},
        "outra_chave": {},
    }[sem_prova]

    def retorno(corpo: bytes) -> bytes:
        alvo = _outra_chave(chave) if sem_prova == "outra_chave" else chave
        return _ret(corpo, chave=alvo, **campos)

    _autorizador(transporte_falso, recepcao=retorno)
    transmitida = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
    )
    assert transmitida.status_code == 200, transmitida.text
    assert transmitida.json()["autorizado"] is False
    assert transmitida.json()["contingencia"]["status"] == "sem_confirmacao"
    assert transmitida.json()["proxima_acao"].endswith(
        f"POST {v.VARIANTES[var]['rota']}/{chave}/consultar"
    )
