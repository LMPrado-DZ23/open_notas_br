"""Desacordo do tomador (610110) e seu cancelamento (610111) sobre CT-e e CT-e OS recebidos, pela rota.

Rota HTTP real, PostgreSQL real e transporte SOAP falso. O documento é o que o tenant **recebeu** (linha de
`documentos_recebidos`, como a distribuição DF-e a grava), e o evento mora em `eventos_recebido`. O que se prova
(MOC CT-e 4.00 §6.5, §6.6 e §5.1.5; a fonte de cada regra está em `app.cte.evento_tomador`):

- 135 grava o `procEventoCTe` no XSD, o evento enviado passa nos dois XSD, `cOrgao` é a UF da chave e o autor é o
  tomador lido do XML do documento (toma3, toma4 e o `toma` do CT-e OS), nunca do corpo;
- registro comum: rejeição não consome sequência, repetição não retransmite, queda é 504 com a tentativa
  pendente, 631 só vale para tentativa pendente nossa, SOAP Fault é 504 como a queda, retorno que não bate não é prova;
- recusas locais sem enviar: 787 (45 dias), 866 (protocolo a cancelar), 205, 218, tomador pessoa física,
  certificado de outra raiz (755), produção não habilitada;
- documento que o tenant não recebeu é `DOCUMENTO_RECEBIDO_NAO_ENCONTRADO`; só o resumo é `RECEBIDO_SEM_XML_COMPLETO`;
- isolamento (outro tenant é 404), escopo de emissão, ambiente, UF sem endpoint e modelo errado na rota.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.core.resiliencia import registro_padrao
from app.cte.evento import SCHEMA_DO_DETALHE, SCHEMA_EVENTO
from app.cte.evento_retorno import SCHEMA_PROC
from app.cte.gerador import gerar as gerar_cte
from app.cteos.gerador import gerar as gerar_cteos
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.documento_recebido import DocumentoRecebido, EventoRecebido
from app.db.models.invoice import NfeEvento
from app.db.models.tenant import Tenant
from app.nfe.transporte import ErroTransporte
from lxml import etree
from sqlalchemy import select

from tests import cteos_comum
from tests.cte_comum import CHAVE as CHAVE_CTE
from tests.cte_comum import dados as dados_cte
from tests.cteos_comum import CHAVE as CHAVE_OS
from tests.cteos_comum import dados as dados_os
from tests.cteos_comum import ret_evento as ret_evento_os

NS = "http://www.portalfiscal.inf.br/cte"
NS_SERVICO = "http://www.portalfiscal.inf.br/cte/wsdl/CTeRecepcaoEventoV4"
PROTOCOLO_CTE = "135260000000001"
PROTOCOLO_DESACORDO = cteos_comum.PROTOCOLO_EVENTO
OBSERVACAO = "A MERCADORIA NAO FOI ENTREGUE NO PRAZO"
CHAVES = {"cte": CHAVE_CTE, "cteos": CHAVE_OS}
ROTAS = {"cte": "cte", "cteos": "cte-os"}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def endpoints(sessao_db) -> None:
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    for modelo in ("57", "67"):
        sessao_db.add(
            WebserviceSefaz(
                modelo=modelo,
                uf="GO",
                ambiente="2",
                servico=ServicoSefaz.CTE_RECEPCAO_EVENTO,
                url=f"https://cte-homologacao.svrs.invalido/ws/Evento{modelo}",
                versao_layout="4.00",
                versao_soap="1.2",
                fonte_url="https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx",
                autorizador="SVRS",
            )
        )
    await sessao_db.commit()


@pytest.fixture
def capturar(transporte_falso):
    enviados: list[dict] = []
    estado: dict = {"resposta": ret("cte")}

    async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append({"url": url, "corpo": corpo})
        resposta = estado["resposta"]
        if isinstance(resposta, BaseException):
            raise resposta
        return resposta

    transporte_falso["impl"] = impl
    return estado, enviados


def ret(familia: str, tipo: str = "610110", cstat: str = "135", **extra) -> bytes:
    extra.setdefault("chave", CHAVES[familia])
    if cstat == "631":
        extra.setdefault("protocolo", None)
    return ret_evento_os(cstat, tipo=tipo, **extra)


def _proc(documento: etree._Element, familia: str) -> str:
    raiz = "cteProc" if familia == "cte" else "cteOSProc"
    texto = etree.tostring(documento).decode()
    return (
        f'<{raiz} xmlns="{NS}" versao="4.00">{texto}<protCTe versao="4.00"><infProt><nProt>{PROTOCOLO_CTE}'
        f"</nProt></infProt></protCTe></{raiz}>"
    )


def xml_do_cte(*, tomador: str = "0") -> str:
    """CT-e (57) gerado pelo motor; `tomador` é o código de `toma3/toma` (0 remetente, de CNPJ do certificado)."""
    documento = gerar_cte(dados_cte())
    toma = documento.find(f".//{{{NS}}}toma3/{{{NS}}}toma")
    toma.text = tomador
    return _proc(documento, "cte")


def xml_do_cteos() -> str:
    return _proc(gerar_cteos(dados_os()), "cteos")


async def receber(
    sessao_db,
    tenant: Tenant,
    familia: str = "cte",
    *,
    xml: str | None = None,
    autorizado_ha: timedelta | None = timedelta(days=3),
    **campos,
) -> DocumentoRecebido:
    """Grava o documento como a distribuição DF-e o grava."""
    base = {
        "tenant_id": tenant.id,
        "modelo": "cte",
        "direcao": "recebido",
        "cnpj": "11222333000181",
        "ambiente": "2",
        "chave": CHAVES[familia],
        "nsu": "000000000000001",
        "tipo": "completo",
        "situacao": "autorizada",
        "protocolo": PROTOCOLO_CTE,
        "autorizado_em": None if autorizado_ha is None else datetime.now(UTC) - autorizado_ha,
        "xml_completo": xml or (xml_do_cte() if familia == "cte" else xml_do_cteos()),
    }
    linha = DocumentoRecebido(**{**base, **campos})
    sessao_db.add(linha)
    await sessao_db.commit()
    return linha


@pytest.fixture
async def tenant(sessao_db, tenant_pronto, endpoints) -> Tenant:
    return (await sessao_db.execute(select(Tenant))).scalars().first()  # type: ignore[return-value]


def url(familia: str, sufixo: str = "") -> str:
    return f"/v1/transportes/{ROTAS[familia]}/{CHAVES[familia]}/desacordo{sufixo}"


async def desacordo(cliente, cab, familia: str = "cte", **extra):
    return await cliente.post(url(familia), json={"observacao": OBSERVACAO, **extra}, headers=cab)


async def cancelar(
    cliente, cab, familia: str = "cte", protocolo: str = PROTOCOLO_DESACORDO, **extra
):
    return await cliente.post(
        url(familia, "/cancelar"), json={"protocolo_desacordo": protocolo, **extra}, headers=cab
    )


def evento_enviado(corpo: bytes) -> etree._Element:
    dados = etree.fromstring(corpo).find(f".//{{{NS_SERVICO}}}cteDadosMsg")
    assert dados is not None
    evento = etree.fromstring(etree.tostring(dados[0]))
    assert etree.XMLSchema(etree.parse(str(SCHEMA_EVENTO))).validate(evento)
    interno = etree.fromstring(etree.tostring(evento.find(f".//{{{NS}}}detEvento")[0]))  # type: ignore[index]
    assert etree.XMLSchema(
        etree.parse(str(SCHEMA_DO_DETALHE[etree.QName(interno).localname]))
    ).validate(interno)
    return evento


async def _eventos(sessao_db) -> list[EventoRecebido]:
    sessao_db.expire_all()
    return list(
        (
            await sessao_db.execute(
                select(EventoRecebido).order_by(
                    EventoRecebido.tipo_evento, EventoRecebido.sequencia
                )
            )
        )
        .scalars()
        .all()
    )


FAMILIAS = pytest.mark.parametrize("familia", ["cte", "cteos"])


class TestDesacordo:
    @FAMILIAS
    async def test_135_grava_a_prova_e_o_autor_e_o_tomador_do_xml(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar, familia: str
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret(familia)
        await receber(sessao_db, tenant, familia)

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"], familia)

        assert resposta.status_code == 200, resposta.text
        assert resposta.json() == {
            "chave": CHAVES[familia],
            "tipo_evento": "610110",
            "sequencia": 1,
            "cstat": "135",
            "motivo": "Evento registrado e vinculado ao CT-e",
            "protocolo": PROTOCOLO_DESACORDO,
            "aceito": True,
            "duplicado": False,
            "comprovado": True,
            "desfecho_pendente": False,
        }
        evento = evento_enviado(enviados[0]["corpo"])
        assert evento.findtext(f".//{{{NS}}}cOrgao") == CHAVES[familia][:2]
        assert evento.findtext(f".//{{{NS}}}CNPJ") == "11222333000181"
        assert evento.findtext(f".//{{{NS}}}tpAmb") == "2"
        assert "Evento" in enviados[0]["url"]
        assert evento.findtext(f".//{{{NS}}}xObs") == OBSERVACAO
        [gravado] = await _eventos(sessao_db)
        assert (gravado.tipo_evento, gravado.sequencia, gravado.cstat) == ("610110", 1, "135")
        assert etree.XMLSchema(etree.parse(str(SCHEMA_PROC))).validate(
            etree.fromstring((gravado.proc_evento or "").encode())
        )
        # Não é evento de documento emitido: nada em nfe_eventos.
        assert (await sessao_db.execute(select(NfeEvento))).scalars().all() == []
        auditoria = (
            (
                await sessao_db.execute(
                    select(AuditoriaEvento).where(AuditoriaEvento.acao.like("%evento_tomador"))
                )
            )
            .scalars()
            .all()
        )
        assert [(item.recurso_id, item.resultado) for item in auditoria] == [
            (CHAVES[familia], "135")
        ]

    async def test_tomador_do_toma4_e_do_cteos(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        """`ide/toma4` do CT-e 57: o autor é o CNPJ de lá."""
        _estado, enviados = capturar
        documento = gerar_cte(dados_cte())
        ide = documento.find(f".//{{{NS}}}ide")
        ide.remove(ide.find(f"{{{NS}}}toma3"))
        toma4 = etree.Element(f"{{{NS}}}toma4")
        for tag, texto in (("toma", "4"), ("CNPJ", "11222333000181"), ("xNome", "TOMADOR QUATRO")):
            etree.SubElement(toma4, f"{{{NS}}}{tag}").text = texto
        ide.insert(0, toma4)
        await receber(sessao_db, tenant, xml=_proc(documento, "cte"))

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert evento_enviado(enviados[0]["corpo"]).findtext(f".//{{{NS}}}CNPJ") == "11222333000181"

    @FAMILIAS
    async def test_o_mesmo_pedido_nao_e_transmitido_de_novo(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar, familia: str
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret(familia)
        await receber(sessao_db, tenant, familia)

        primeira = await desacordo(cliente, tenant_pronto["cabecalho"], familia)
        segunda = await desacordo(cliente, tenant_pronto["cabecalho"], familia)

        assert segunda.json() == {**primeira.json(), "duplicado": True}
        assert len(enviados) == 1

    async def test_conteudo_novo_sai_na_sequencia_seguinte(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        estado, _enviados = capturar
        await receber(sessao_db, tenant)
        await desacordo(cliente, tenant_pronto["cabecalho"])
        estado["resposta"] = ret("cte", sequencia=2)

        segunda = await desacordo(
            cliente, tenant_pronto["cabecalho"], observacao="OUTRA OBSERVACAO DO TOMADOR"
        )

        assert segunda.status_code == 200, segunda.text
        assert segunda.json()["sequencia"] == 2
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [
            (1, "135"),
            (2, "135"),
        ]

    async def test_rejeicao_nao_consome_sequencia(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        estado, enviados = capturar
        estado["resposta"] = ret("cte", cstat="574", protocolo=None)
        await receber(sessao_db, tenant)

        recusado = await desacordo(cliente, tenant_pronto["cabecalho"])
        assert (recusado.status_code, recusado.json()["aceito"]) == (200, False)

        estado["resposta"] = ret("cte")
        aceito = await desacordo(cliente, tenant_pronto["cabecalho"])
        assert (aceito.json()["sequencia"], aceito.json()["aceito"]) == (1, True)
        assert len(enviados) == 2
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, "135")]

    async def test_queda_e_504_pendente_e_o_631_da_repeticao_resolve(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = TimeoutError("sem resposta")
        await receber(sessao_db, tenant)

        caiu = await desacordo(cliente, tenant_pronto["cabecalho"])
        assert (caiu.status_code, caiu.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == [(1, None)]

        estado["resposta"] = ret("cte", cstat="631")
        repetido = await desacordo(cliente, tenant_pronto["cabecalho"])
        assert (repetido.json()["aceito"], repetido.json()["comprovado"]) == (True, False)

    async def test_recusa_da_repeticao_nao_resolve_a_tentativa_sem_resposta(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        estado, enviados = capturar
        await receber(sessao_db, tenant)
        estado["resposta"] = ErroTransporte("sem resposta")
        assert (await desacordo(cliente, tenant_pronto["cabecalho"])).status_code == 504
        estado["resposta"] = ret("cte", cstat="108")
        recusada = await desacordo(cliente, tenant_pronto["cabecalho"])
        assert (recusada.json()["cstat"], recusada.json()["aceito"]) == ("108", False)
        [pendente] = await _eventos(sessao_db)
        assert (pendente.sequencia, pendente.cstat, pendente.reservado_ate) == (1, None, None)
        estado["resposta"] = ret("cte", cstat="631")
        for _ in range(2):
            existe = await desacordo(cliente, tenant_pronto["cabecalho"])
            assert (existe.json()["sequencia"], existe.json()["comprovado"]) == (1, False)
        assert len(enviados) == 3, "depois do 631 da própria tentativa nada mais sai"

    async def test_631_sem_pendente_nossa_e_409(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret("cte", cstat="631")
        await receber(sessao_db, tenant)

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert (resposta.status_code, resposta.json()["codigo"]) == (409, "EVENTO_SEQUENCIA_EM_USO")

    async def test_soap_fault_e_falha_de_transporte(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        estado, _enviados = capturar
        await receber(sessao_db, tenant)
        estado["resposta"] = (
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            b"<soap:Fault><soap:Code><soap:Value>soap:Receiver</soap:Value></soap:Code>"
            b'<soap:Reason><soap:Text xml:lang="pt">falha</soap:Text></soap:Reason>'
            b"</soap:Fault></soap:Body></soap:Envelope>"
        )
        # O Fault no evento não prova que ele ficou de fora: 504, como a queda.
        assert (await desacordo(cliente, tenant_pronto["cabecalho"])).status_code == 504
        estado["resposta"] = ErroTransporte("timeout")
        assert (await desacordo(cliente, tenant_pronto["cabecalho"])).status_code == 504

    @pytest.mark.parametrize(
        "troca",
        [{"sequencia": 2}, {"tp_amb": "1"}, {"chave": "9" * 44}, {"tipo": "610111"}],
        ids=["sequencia", "ambiente", "chave", "tipo"],
    )
    async def test_retorno_que_nao_bate_nao_e_prova(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar, troca: dict
    ) -> None:
        estado, _enviados = capturar
        argumentos = dict(troca)
        estado["resposta"] = ret("cte", argumentos.pop("tipo", "610110"), **argumentos)
        await receber(sessao_db, tenant)

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 504, resposta.text
        [pendente] = await _eventos(sessao_db)
        assert (pendente.cstat, pendente.proc_evento) == (None, None)


class TestCancelamentoDoDesacordo:
    async def test_cancela_o_desacordo_registrado(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        estado, enviados = capturar
        await receber(sessao_db, tenant)
        registrado = await desacordo(cliente, tenant_pronto["cabecalho"])
        estado["resposta"] = ret("cte", "610111", protocolo="135260000000003")

        resposta = await cancelar(
            cliente, tenant_pronto["cabecalho"], protocolo=registrado.json()["protocolo"]
        )

        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["tipo_evento"], resposta.json()["aceito"]) == ("610111", True)
        evento = evento_enviado(enviados[1]["corpo"])
        assert evento.findtext(f".//{{{NS}}}nProtEvPrestDes") == registrado.json()["protocolo"]
        repetido = await cancelar(
            cliente, tenant_pronto["cabecalho"], protocolo=registrado.json()["protocolo"]
        )
        assert repetido.json() == {**resposta.json(), "duplicado": True}
        assert len(enviados) == 2

    async def test_depois_do_cancelamento_o_mesmo_desacordo_e_evento_novo(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        estado, enviados = capturar
        await receber(sessao_db, tenant)
        primeiro = await desacordo(cliente, tenant_pronto["cabecalho"])
        estado["resposta"] = ret("cte", "610111", protocolo="135260000000003")
        await cancelar(cliente, tenant_pronto["cabecalho"], protocolo=primeiro.json()["protocolo"])
        estado["resposta"] = ret("cte", sequencia=2, protocolo="135260000000004")

        novo = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert (novo.json()["sequencia"], novo.json()["duplicado"]) == (2, False)
        assert len(enviados) == 3

    async def test_protocolo_que_nao_e_de_desacordo_ativo_e_866(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        _estado, enviados = capturar
        await receber(sessao_db, tenant)

        resposta = await cancelar(cliente, tenant_pronto["cabecalho"], protocolo="999999999999999")

        assert (resposta.status_code, resposta.json()["codigo"]) == (
            409,
            "EVENTO_NAO_PERMITIDO_NO_ESTADO",
        )
        assert "866" in resposta.json()["detail"]
        assert enviados == []


class TestCancelamentoDoCteOs:
    async def test_cancela_o_desacordo_do_cte_os(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        estado, _enviados = capturar
        estado["resposta"] = ret("cteos")
        await receber(sessao_db, tenant, "cteos")
        registrado = await desacordo(cliente, tenant_pronto["cabecalho"], "cteos")
        estado["resposta"] = ret("cteos", "610111", protocolo="135260000000003")

        resposta = await cancelar(
            cliente, tenant_pronto["cabecalho"], "cteos", protocolo=registrado.json()["protocolo"]
        )

        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["tipo_evento"], resposta.json()["aceito"]) == ("610111", True)


class TestBordasDoRegistro:
    async def test_observacao_que_so_tem_espaco_passa_no_corpo_e_o_construtor_recusa(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        _estado, enviados = capturar
        await receber(sessao_db, tenant)

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"], observacao=" " * 14 + "X")

        assert (resposta.status_code, resposta.json()["codigo"]) == (422, "PEDIDO_INVALIDO")
        assert enviados == []

    async def test_outra_requisicao_resolveu_a_intencao_durante_a_espera(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar, monkeypatch
    ) -> None:
        from app.cte import evento_tomador
        from sqlalchemy import update

        _estado, enviados = capturar
        await receber(sessao_db, tenant)
        original = evento_tomador.travar
        chamadas = 0

        async def travar(db, tenant_id, nome):
            nonlocal chamadas
            chamadas += 1
            if chamadas == 2:
                await sessao_db.execute(
                    update(EventoRecebido).values(cstat="135", proc_evento="<procEventoCTe/>")
                )
                await sessao_db.commit()
            await original(db, tenant_id, nome)

        monkeypatch.setattr(evento_tomador, "travar", travar)

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert (resposta.status_code, resposta.json()["codigo"]) == (
            409,
            "IDEMPOTENCIA_EM_ANDAMENTO",
        )
        # A trava só volta depois da rede: esta enviou, mas não gravou por cima do desfecho da outra.
        assert len(enviados) == 1
        [linha] = await _eventos(sessao_db)
        assert (linha.cstat, linha.protocolo_evento) == ("135", None)


class TestRecusasLocais:
    @pytest.mark.parametrize(
        ("dias", "esperado"), [(46, 409), (44, 200)], ids=["mais-de-45-dias", "dentro-do-prazo"]
    )
    async def test_prazo_de_45_dias_da_autorizacao_787(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar, dias: int, esperado: int
    ) -> None:
        _estado, enviados = capturar
        await receber(sessao_db, tenant, autorizado_ha=timedelta(days=dias))

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == esperado, resposta.text
        if esperado == 409:
            assert (
                resposta.json()["codigo"] == "EVENTO_FORA_DO_PRAZO"
                and "787" in resposta.json()["detail"]
            )
            assert enviados == []

    async def test_sem_data_de_autorizacao_nao_da_para_conferir_o_prazo(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        _estado, enviados = capturar
        await receber(sessao_db, tenant, autorizado_ha=None)

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 409 and "787" in resposta.json()["detail"]
        assert enviados == []

    @pytest.mark.parametrize(
        ("situacao", "protocolo", "regra"),
        [
            ("cancelada", PROTOCOLO_CTE, "218"),
            ("denegada", PROTOCOLO_CTE, "205"),
            ("autorizada", None, "222"),
        ],
    )
    async def test_documento_cancelado_denegado_ou_sem_protocolo(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar, situacao, protocolo, regra
    ) -> None:
        _estado, enviados = capturar
        await receber(sessao_db, tenant, situacao=situacao, protocolo=protocolo)

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert (resposta.status_code, resposta.json()["codigo"]) == (
            409,
            "EVENTO_NAO_PERMITIDO_NO_ESTADO",
        )
        assert regra in resposta.json()["detail"] and enviados == []

    async def test_tomador_pessoa_fisica_nao_passa_pelo_servico_web(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        _estado, enviados = capturar
        raiz = etree.fromstring(xml_do_cte(tomador="0").encode())
        rem = raiz.find(f".//{{{NS}}}infCte/{{{NS}}}rem")
        rem.remove(rem.find(f"{{{NS}}}CNPJ"))
        cpf = etree.Element(f"{{{NS}}}CPF")
        cpf.text = "11144477735"
        rem.insert(0, cpf)
        await receber(sessao_db, tenant, xml=etree.tostring(raiz).decode())

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert (resposta.status_code, resposta.json()["codigo"]) == (
            409,
            "EVENTO_NAO_PERMITIDO_NO_ESTADO",
        )
        assert "pessoa física" in resposta.json()["detail"] and enviados == []

    async def test_tomador_sem_identificacao_no_xml(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        _estado, enviados = capturar
        await receber(
            sessao_db, tenant, xml=f'<cteProc xmlns="{NS}"><CTe><infCte/></CTe></cteProc>'
        )

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 409 and "desconhecido" in resposta.json()["detail"]
        assert enviados == []

    async def test_certificado_de_outra_raiz_nao_assina_pelo_tomador_755(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        _estado, enviados = capturar
        # toma3/toma = 3 (destinatário, CNPJ 11444777...): o certificado do tenant é de 11222333...
        await receber(sessao_db, tenant, xml=xml_do_cte(tomador="3"))

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert (resposta.status_code, resposta.json()["codigo"]) == (
            422,
            "CERTIFICADO_CNPJ_BASE_DIVERGENTE",
        )
        assert "755" in resposta.json()["detail"] and enviados == []

    async def test_tenant_sem_certificado(
        self, cliente, sessao_db, endpoints, transporte_falso
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        sem = await tenant_com_escopo(cliente)
        dono = (
            await sessao_db.execute(select(Tenant).where(Tenant.slug == sem["tenant"]["slug"]))
        ).scalar_one()
        await receber(sessao_db, dono)

        resposta = await desacordo(cliente, sem["cabecalho"])

        assert (resposta.status_code, resposta.json()["codigo"]) == (422, "CERTIFICADO_AUSENTE")

    async def test_observacao_fora_de_15_a_255_e_422(
        self, cliente, tenant_pronto, tenant, sessao_db
    ) -> None:
        await receber(sessao_db, tenant)
        for observacao in ("CURTA", "X" * 256):
            resposta = await desacordo(cliente, tenant_pronto["cabecalho"], observacao=observacao)
            assert resposta.status_code == 422

    async def test_fora_do_xsd_e_regra_leiaute(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        _estado, enviados = capturar
        await receber(sessao_db, tenant)

        resposta = await desacordo(
            cliente, tenant_pronto["cabecalho"], observacao="OBSERVACAO 日本 DO TOMADOR"
        )

        assert (resposta.status_code, resposta.json()["codigo"]) == (422, "REGRA_LEIAUTE")
        assert enviados == [] and await _eventos(sessao_db) == []

    async def test_producao_nao_habilitada_nao_envia(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        _estado, enviados = capturar
        await receber(sessao_db, tenant, ambiente="1")

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert enviados == [] and await _eventos(sessao_db) == []

    @pytest.mark.parametrize("escopos", [None, ["leitura"]], ids=["chave-legada", "so-leitura"])
    async def test_sem_o_escopo_de_emissao_nao_transmite(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar, escopos
    ) -> None:
        _estado, enviados = capturar
        await receber(sessao_db, tenant)
        tenant.api_key_escopos = escopos
        await sessao_db.commit()

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert (resposta.status_code, resposta.json()["codigo"]) == (403, "ESCOPO_INSUFICIENTE")
        assert enviados == []

    async def test_uf_sem_endpoint_de_evento_e_501(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        from app.db.models.webservice_sefaz import WebserviceSefaz
        from sqlalchemy import delete

        _estado, enviados = capturar
        await receber(sessao_db, tenant)
        await sessao_db.execute(delete(WebserviceSefaz))
        await sessao_db.commit()

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert resposta.status_code == 501 and enviados == []
        assert [(e.sequencia, e.cstat) for e in await _eventos(sessao_db)] == []


class TestDocumentoRecebido:
    @FAMILIAS
    async def test_documento_que_o_tenant_nao_recebeu_tem_codigo_proprio(
        self, cliente, tenant_pronto, endpoints, capturar, familia: str
    ) -> None:
        _estado, enviados = capturar

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"], familia)

        assert (resposta.status_code, resposta.json()["codigo"]) == (
            404,
            "DOCUMENTO_RECEBIDO_NAO_ENCONTRADO",
        )
        assert enviados == []

    async def test_documento_so_emitido_pelo_tenant_nao_conta(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        from app.db.models.invoice import FiscalDocument

        sessao_db.add(
            FiscalDocument(
                tenant_id=tenant.id, tipo_documento="cte", ambiente="homologacao", chave=CHAVE_CTE
            )
        )
        await sessao_db.commit()

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert resposta.json()["codigo"] == "DOCUMENTO_RECEBIDO_NAO_ENCONTRADO"

    async def test_outro_tenant_nao_ve_o_documento(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        _estado, enviados = capturar
        await receber(sessao_db, tenant)
        outro = await tenant_com_escopo(cliente)

        resposta = await desacordo(cliente, outro["cabecalho"])

        assert (resposta.status_code, resposta.json()["codigo"]) == (
            404,
            "DOCUMENTO_RECEBIDO_NAO_ENCONTRADO",
        )
        assert enviados == []

    async def test_so_o_resumo_chegou(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        _estado, enviados = capturar
        await receber(sessao_db, tenant, tipo="resumo", xml_completo=None, xml_resumo="<resCTe/>")

        resposta = await desacordo(cliente, tenant_pronto["cabecalho"])

        assert (resposta.status_code, resposta.json()["codigo"]) == (
            409,
            "RECEBIDO_SEM_XML_COMPLETO",
        )
        assert enviados == []

    async def test_ambiente_divergente_e_ambiguidade(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        _estado, enviados = capturar
        await receber(sessao_db, tenant)
        divergente = await desacordo(cliente, tenant_pronto["cabecalho"], ambiente="producao")
        assert divergente.json()["codigo"] == "DOCUMENTO_RECEBIDO_NAO_ENCONTRADO"

        await receber(sessao_db, tenant, cnpj="11222333000262", ambiente="2")
        ambigua = await desacordo(cliente, tenant_pronto["cabecalho"])
        assert (ambigua.status_code, ambigua.json()["codigo"]) == (422, "PEDIDO_INVALIDO")
        assert "mais de um escopo" in ambigua.json()["detail"]
        assert enviados == []

    async def test_chave_de_outro_modelo_na_rota(
        self, cliente, tenant_pronto, tenant, sessao_db, capturar
    ) -> None:
        _estado, enviados = capturar
        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE_OS}/desacordo",
            json={"observacao": OBSERVACAO},
            headers=tenant_pronto["cabecalho"],
        )
        assert (resposta.status_code, resposta.json()["codigo"]) == (422, "PEDIDO_INVALIDO")
        assert "modelo 67" in resposta.json()["detail"] and enviados == []

    async def test_chave_com_digito_de_outro_alfabeto_e_422(
        self, cliente, tenant_pronto, endpoints
    ) -> None:
        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE_CTE[:-1] + chr(0x0661)}/desacordo",
            json={"observacao": OBSERVACAO},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422

    async def test_protocolo_fora_de_15_digitos_e_422(
        self, cliente, tenant_pronto, endpoints
    ) -> None:
        for protocolo in ("123", "1234567890123A5", chr(0x0661) * 15):
            resposta = await cancelar(cliente, tenant_pronto["cabecalho"], protocolo=protocolo)
            assert resposta.status_code == 422


@pytest.mark.parametrize("familia", ["cte", "cteos"])
@pytest.mark.parametrize(
    "xml", ["<cteProc", "nao e xml", "   "], ids=["truncado", "texto", "espaco"]
)
async def test_xml_recebido_ilegivel_e_erro_do_catalogo(
    cliente, tenant_pronto, tenant, sessao_db, capturar, familia: str, xml: str
) -> None:
    await receber(sessao_db, tenant, familia, xml=xml)

    resposta = await desacordo(cliente, tenant_pronto["cabecalho"], familia)

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert await _eventos(sessao_db) == []


async def test_desacordo_nao_segura_a_trava_na_rede_e_guarda_retorno_sem_prova(
    cliente, tenant_pronto, tenant, sessao_db, transporte_falso
) -> None:
    from app.core.idempotencia import identificador
    from app.db.session import obter_sessionmaker
    from sqlalchemy import text

    await receber(sessao_db, tenant)
    vistas: list[bool] = []
    respostas = [ret("cte"), ret("cte", motivo="x" * 300)]

    async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        async with obter_sessionmaker()() as outra:
            obtida = (
                await outra.execute(
                    text("select pg_try_advisory_xact_lock(:c)"),
                    {"c": identificador(tenant.id, f"evento:cte:{CHAVES['cte']}:610110")},
                )
            ).scalar_one()
            await outra.rollback()
        vistas.append(bool(obtida))
        return respostas.pop(0)

    transporte_falso["impl"] = impl
    primeira = await desacordo(cliente, tenant_pronto["cabecalho"], "cte")
    assert primeira.status_code == 200, primeira.text
    assert vistas == [True]

    # Segunda sequência, com retorno que responde 135 mas não serve de prova.
    segunda = await desacordo(
        cliente, tenant_pronto["cabecalho"], "cte", observacao="OUTRA OBSERVACAO"
    )
    assert segunda.status_code == 504, segunda.text
    assert "não respondeu" not in segunda.json()["detail"]
    pendente = [e for e in await _eventos(sessao_db) if e.cstat is None]
    assert len(pendente) == 1
    assert "x" * 300 in (pendente[0].motivo or "")


async def test_desacordo_duas_iguais_ao_mesmo_tempo_enviam_uma_vez_so(
    cliente, tenant_pronto, tenant, sessao_db, transporte_falso
) -> None:
    """Duas requisições iguais ao mesmo tempo: a segunda não envia (reserva), e a primeira conclui."""
    import asyncio

    entrou = asyncio.Event()
    liberar = asyncio.Event()
    chamadas: list[int] = []

    async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        chamadas.append(1)
        if len(chamadas) > 1:  # um segundo envio é o defeito: não prende o teste
            return ret("cte")
        entrou.set()
        await liberar.wait()
        return ret("cte")

    transporte_falso["impl"] = impl
    await receber(sessao_db, tenant)
    primeira = asyncio.create_task(desacordo(cliente, tenant_pronto["cabecalho"]))
    await entrou.wait()
    segunda = await desacordo(cliente, tenant_pronto["cabecalho"])
    assert segunda.status_code == 409, segunda.text
    assert segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    liberar.set()
    assert (await primeira).status_code == 200
    assert chamadas == [1]
