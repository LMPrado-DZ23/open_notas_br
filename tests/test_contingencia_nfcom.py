"""Contingência off-line da NFCom (62) por rota HTTP + PostgreSQL + transporte falso (nada sai da máquina).

Fontes (`sources/oficiais/nfcom-2026-12-13/`):

- MOC NFCom 1.00a, Visão Geral, §11 e §11.1: emissão sem autorização prévia, `tpEmis` 2, `dhCont`/`xJust`
  obrigatórios, transmissão "até o final do primeiro dia útil subsequente" e **a mesma chave** depois; §11.2 e
  §9.2.2: QR Code com `sign`, assinatura RSA-SHA1 (Base64) da chave pelo certificado que assina a NFCom;
- Anexo I: G04/G05 (dhCont e xJust só no off-line, rejeições 415/416), G06 (dhCont até a emissão, 417), G38 (depois
  de 120 h a autorização sai fora de prazo, 150), G40 (204, duplicidade da mesma chave), G146 a G148 (sign);
- Anexo II §2.1.3: "EMITIDO EM CONTINGÊNCIA" e "Pendente de autorização" no lugar do protocolo.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime

import pytest
from app.danfe.comum import TEXTO_CONTINGENCIA_FATURA, TEXTO_SEM_PROTOCOLO
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from lxml import etree
from sqlalchemy import select

from tests import nfcom_comum as c
from tests.disputa import GravacaoConcorrente, situacao_gravada
from tests.golden_pdf import texto_normalizado
from tests.idempotencia_comum import com_chave
from tests.verificacao_xmldsig import erros_xsd, verificar_assinatura

NS = f"{{{c.NS}}}"
#: Sexta-feira: o primeiro dia útil seguinte é a segunda (MOC §11.1).
EMISSAO = "2026-12-11T10:00:00-03:00"
PRAZO = datetime.fromisoformat("2026-12-14T23:59:59-03:00")
JUSTIFICATIVA = "Falha de comunicacao com o autorizador da NFCom"
CONTINGENCIA = {"dh_cont": "2026-12-11T09:30:00-03:00", "justificativa": JUSTIFICATIVA}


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


def _pedido(**extra) -> dict:
    return {
        "serie": 1,
        "dhEmi": EMISSAO,
        "emitente": c.emitente(),
        "documento": c.documento(),
        "tipo_emissao": "2",
        "contingencia": CONTINGENCIA,
        **extra,
    }


async def _emitir_offline(cliente, tenant, **extra) -> dict:
    resposta = await cliente.post(
        "/v1/nfcom/emitir", json=_pedido(**extra), headers=com_chave(tenant["cabecalho"])
    )
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def _documento(sessao_db, chave: str) -> FiscalDocument:
    sessao_db.expire_all()
    return (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).scalar_one()


def _sem_rede(estado) -> list[bytes]:
    enviados: list[bytes] = []

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        raise AssertionError("a emissão off-line não transmite")

    estado["impl"] = responder
    return enviados


def _responder(estado, resposta, enviados: list[bytes] | None = None) -> None:
    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if enviados is not None:
            enviados.append(corpo)
        if isinstance(resposta, Exception):
            raise resposta
        return resposta(corpo) if callable(resposta) else resposta

    estado["impl"] = responder


class TestEmissaoOffline:
    async def test_gera_assina_e_grava_sem_transmitir_com_tpemis_2_dhcont_xjust_e_sign(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        enviados = _sem_rede(transporte_falso)

        corpo = await _emitir_offline(cliente, tenant)

        assert enviados == []
        chave = corpo["chave"]
        # MOC §11.2: nova chave com o tpEmis 2 (posição 35 da chave, §2.1.3).
        assert chave[34] == "2" and chave[35] == "0"
        assert corpo["autorizado"] is False and corpo["cstat"] is None
        assert corpo["motivo"].startswith("emitida em contingência off-line")
        documento = await _documento(sessao_db, chave)
        xml = documento.xml_assinado.encode()
        assert erros_xsd(xml, "nfcom-1.00/nfcom_v1.00.xsd") == []
        assert verificar_assinatura(xml, tenant["cert_der"]).tag == f"{NS}infNFCom"
        ide = etree.fromstring(xml).find(f"{NS}infNFCom/{NS}ide")
        assert ide.findtext(f"{NS}tpEmis") == "2"
        assert ide.findtext(f"{NS}dhCont") == "2026-12-11T09:30:00-03:00"
        assert ide.findtext(f"{NS}xJust") == JUSTIFICATIVA
        assert ide.findtext(f"{NS}cNF") == chave[36:43]
        # §9.2.2: sign = RSA-SHA1 (Base64) dos 44 caracteres da chave, pelo certificado que assinou a NFCom.
        qr = etree.fromstring(xml).findtext(f"{NS}infNFComSupl/{NS}qrCodNFCom")
        # O Base64 do sign tem "+" e "/" crus (o padrão do XSD os aceita): lido sem decodificar a URL.
        url, sign = qr.split("&sign=")
        assert url.endswith(f"?chNFCom={chave}&tpAmb=2")
        x509.load_der_x509_certificate(tenant["cert_der"]).public_key().verify(
            base64.b64decode(sign),
            chave.encode("ascii"),
            padding.PKCS1v15(),
            hashes.SHA1(),  # nosec B303 - o manual fixa RSA-SHA1
        )

    async def test_linha_de_contingencia_com_o_prazo_do_primeiro_dia_util_seguinte(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        _sem_rede(transporte_falso)

        corpo = await _emitir_offline(cliente, tenant)

        linha = (
            await sessao_db.execute(
                select(DocumentoContingencia).where(DocumentoContingencia.chave == corpo["chave"])
            )
        ).scalar_one()
        assert (linha.modelo, linha.tp_emis, linha.uf, linha.ambiente, linha.status) == (
            "62",
            "2",
            "RS",
            "2",
            "pendente",
        )
        assert linha.prazo_transmissao == PRAZO
        assert linha.justificativa == JUSTIFICATIVA
        assert linha.dh_cont == datetime.fromisoformat(CONTINGENCIA["dh_cont"])
        saida = corpo["contingencia"]
        assert saida["modalidade"] == "off-line" and saida["autorizador"] == "normal"
        assert datetime.fromisoformat(saida["prazo_transmissao"]) == PRAZO
        assert saida["fora_do_prazo"] is (datetime.now(UTC) > PRAZO)
        assert "MOC NFCom 1.00a" in saida["fonte"]
        listada = await cliente.get(
            "/v1/contingencia", params={"modelo": "62"}, headers=tenant["cabecalho"]
        )
        assert [item["chave"] for item in listada.json()] == [corpo["chave"]]
        auditoria = (
            await sessao_db.execute(
                select(AuditoriaEvento).where(AuditoriaEvento.recurso_id == corpo["chave"])
            )
        ).scalar_one()
        assert auditoria.resultado == "contingencia"

    @pytest.mark.parametrize(
        ("extra", "campo"),
        [
            ({"contingencia": None}, "contingencia"),
            ({"tipo_emissao": "1"}, "contingencia"),
            (
                {
                    "contingencia": {
                        "dh_cont": CONTINGENCIA["dh_cont"],
                        "justificativa": " " * 10 + "x" * 10,
                    }
                },
                "justificativa",
            ),
        ],
        ids=["offline-sem-dhcont", "normal-com-dhcont", "xjust-curto-sem-espacos"],
    )
    async def test_g04_g05_dhcont_e_xjust_so_no_offline(
        self, cliente, tenant, transporte_falso, extra, campo
    ) -> None:
        enviados = _sem_rede(transporte_falso)

        resposta = await cliente.post(
            "/v1/nfcom/emitir", json=_pedido(**extra), headers=com_chave(tenant["cabecalho"])
        )

        assert resposta.status_code == 422, resposta.text
        assert campo in resposta.text
        assert enviados == []

    async def test_g06_dhcont_depois_da_emissao_recusa_sem_consumir_numero(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        _sem_rede(transporte_falso)
        depois = {"dh_cont": "2026-12-11T10:00:01-03:00", "justificativa": JUSTIFICATIVA}

        recusada = await cliente.post(
            "/v1/nfcom/emitir",
            json=_pedido(contingencia=depois),
            headers=com_chave(tenant["cabecalho"]),
        )

        assert recusada.status_code == 422, recusada.text
        assert recusada.json()["codigo"] == "REGRA_LEIAUTE"
        assert "G06 (rejeição 417)" in recusada.text
        assert (await _emitir_offline(cliente, tenant))["numero"] == 1

    async def test_offline_tambem_exige_producao_habilitada(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _sem_rede(transporte_falso)

        resposta = await cliente.post(
            "/v1/nfcom/emitir",
            json=_pedido(ambiente="producao"),
            headers=com_chave(tenant["cabecalho"]),
        )

        assert resposta.status_code in (403, 409), resposta.text


class TestTransmissaoPosterior:
    async def test_mesma_chave_e_mesmo_xml_autorizados_gravam_o_nfcomproc(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        _sem_rede(transporte_falso)
        chave = (await _emitir_offline(cliente, tenant))["chave"]
        assinado = (await _documento(sessao_db, chave)).xml_assinado
        enviados: list[bytes] = []
        _responder(transporte_falso, lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo)), enviados)

        resposta = await cliente.post(
            f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizado"] is True and corpo["cstat"] == "100"
        assert corpo["protocolo"] == c.PROTOCOLO
        assert corpo["contingencia"]["status"] == "autorizada"
        # §11.1: a mesma chave e o mesmo XML assinado na emissão, sem gerar nada.
        assert len(enviados) == 1 and c.chave_do_envio(enviados[0]) == chave
        assert etree.tostring(c._nfcom_do_envio(enviados[0]), method="c14n") == etree.tostring(
            etree.fromstring(assinado.encode()), method="c14n"
        )
        documento = await _documento(sessao_db, chave)
        assert documento.protocolo == c.PROTOCOLO
        assert erros_xsd(documento.xml_autorizado.encode(), "nfcom-1.00/procNFCom_v1.00.xsd") == []
        situacao = (await cliente.get(f"/v1/nfcom/{chave}", headers=tenant["cabecalho"])).json()
        assert situacao["autorizado"] is True and situacao["cstat"] == "100"

    async def test_150_fora_de_prazo_continua_sendo_autorizacao(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _sem_rede(transporte_falso)
        chave = (await _emitir_offline(cliente, tenant))["chave"]
        _responder(transporte_falso, lambda corpo: c.ret_nfcom(chave, cstat="150"))

        corpo = (
            await cliente.post(f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"])
        ).json()

        assert corpo["autorizado"] is True and corpo["cstat"] == "150"
        assert corpo["contingencia"]["status"] == "autorizada"

    async def test_rejeicao_fica_rejeitada_e_permite_nova_tentativa(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        _sem_rede(transporte_falso)
        chave = (await _emitir_offline(cliente, tenant))["chave"]
        _responder(transporte_falso, c.ret_nfcom(chave, cstat="228", com_protocolo=False))

        corpo = (
            await cliente.post(f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"])
        ).json()

        assert corpo["autorizado"] is False and corpo["cstat"] == "228"
        assert corpo["contingencia"]["status"] == "rejeitada"
        assert (await _documento(sessao_db, chave)).protocolo is None

    @pytest.mark.parametrize(
        "retorno",
        [
            lambda chave: c.ret_nfcom(chave, cstat="204", com_protocolo=False),
            lambda chave: c.ret_nfcom("4" * 44),
            lambda chave: c.ret_nfcom(chave, tp_amb="1"),
            lambda chave: c.ret_nfcom(chave, protocolo="343260000000012"),
            # verAplic vazio: o protNFCom desta chave e ambiente não monta um nfcomProc válido no XSD.
            lambda chave: c.ret_nfcom(chave).replace(
                b"SVRS</verAplic><chNFCom>", b"</verAplic><chNFCom>"
            ),
        ],
        ids=[
            "204-duplicidade",
            "protocolo-de-outra-chave",
            "outro-ambiente",
            "nprot-de-15",
            "protnfcom-fora-do-xsd",
        ],
    )
    async def test_duplicidade_e_autorizacao_sem_prova_ficam_sem_confirmacao(
        self, cliente, tenant, transporte_falso, sessao_db, retorno
    ) -> None:
        _sem_rede(transporte_falso)
        chave = (await _emitir_offline(cliente, tenant))["chave"]
        _responder(transporte_falso, retorno(chave))

        corpo = (
            await cliente.post(f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"])
        ).json()

        assert corpo["autorizado"] is False and corpo["protocolo"] is None
        assert corpo["contingencia"]["status"] == "sem_confirmacao"
        assert corpo["proxima_acao"].endswith(f"POST /v1/nfcom/{chave}/consultar")
        documento = await _documento(sessao_db, chave)
        assert documento.protocolo is None and documento.xml_autorizado is None

    async def test_sem_resposta_fica_sem_confirmacao_e_o_rotulo_interno_nao_sai_como_cstat(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        _sem_rede(transporte_falso)
        chave = (await _emitir_offline(cliente, tenant))["chave"]
        _responder(transporte_falso, TimeoutError("sem resposta"))

        resposta = await cliente.post(
            f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
        )

        assert resposta.status_code == 504, resposta.text
        situacao = (await cliente.get(f"/v1/nfcom/{chave}", headers=tenant["cabecalho"])).json()
        assert situacao["cstat"] is None and situacao["sem_confirmacao"] is True
        linha = (await cliente.get(f"/v1/contingencia/{chave}", headers=tenant["cabecalho"])).json()
        assert linha["status"] == "sem_confirmacao"

    @pytest.mark.parametrize("queda", [False, True], ids=["rejeicao", "queda"])
    async def test_resposta_atrasada_relida_com_trava_nao_troca_a_autorizacao_da_consulta(
        self, cliente, tenant, transporte_falso, sessao_db, queda: bool
    ) -> None:
        _sem_rede(transporte_falso)
        chave = (await _emitir_offline(cliente, tenant))["chave"]
        documento = await _documento(sessao_db, chave)
        prova = "<nfcomProc>gravada pela consulta</nfcomProc>"

        async with GravacaoConcorrente() as outra:

            async def autorizador(*, url, corpo, timeout_s):
                await outra.segurar(
                    documento.id, codigo_status="100", protocolo=c.PROTOCOLO, xml_autorizado=prova
                )
                if queda:
                    raise TimeoutError("sem resposta")
                return c.ret_nfcom(chave, cstat="228", com_protocolo=False)

            transporte_falso["impl"] = autorizador
            resposta = await cliente.post(
                f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
            )

        assert await situacao_gravada(documento.id) == ("100", c.PROTOCOLO, prova)
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["ja_autorizado"] is True and corpo["cstat"] == "100"
        assert corpo["contingencia"]["status"] == "autorizada"

    async def test_consulta_pela_chave_regulariza_a_linha(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _sem_rede(transporte_falso)
        chave = (await _emitir_offline(cliente, tenant))["chave"]
        _responder(transporte_falso, c.ret_cons_sit(chave))

        consultada = await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])

        assert consultada.json()["autorizado"] is True
        linha = (await cliente.get(f"/v1/contingencia/{chave}", headers=tenant["cabecalho"])).json()
        assert linha["status"] == "autorizada"


class TestDanfeCom:
    async def test_emitido_em_contingencia_no_lugar_do_protocolo_sem_dhcont_nem_xjust(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _sem_rede(transporte_falso)
        chave = (await _emitir_offline(cliente, tenant))["chave"]

        pdf = await cliente.get(
            f"/v1/contingencia/{chave}/representacao", headers=tenant["cabecalho"]
        )

        assert pdf.status_code == 200, pdf.text
        texto = texto_normalizado(pdf.content)
        # Na Divisão III, no lugar do protocolo, e nos avisos (cabeçalho e área de mensagem fiscal).
        for linha in TEXTO_CONTINGENCIA_FATURA:
            assert texto.count(linha) == 3, linha
        assert TEXTO_SEM_PROTOCOLO not in texto
        # §11.1: dhCont e xJust "não serão impressos no DANFE-COM".
        assert JUSTIFICATIVA not in texto

    async def test_depois_da_autorizacao_sai_o_protocolo(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _sem_rede(transporte_falso)
        chave = (await _emitir_offline(cliente, tenant))["chave"]
        _responder(transporte_falso, c.ret_nfcom(chave))
        await cliente.post(f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"])

        texto = texto_normalizado(
            (
                await cliente.get(
                    f"/v1/contingencia/{chave}/representacao", headers=tenant["cabecalho"]
                )
            ).content
        )

        assert c.PROTOCOLO in texto
        assert TEXTO_CONTINGENCIA_FATURA[1] not in texto


def test_sign_vai_no_offline_e_so_nele() -> None:
    """MOC §9.2.2 e G146/G147: o gerador recusa sign no normal e a falta dele no off-line."""
    from app.nfcom import gerador
    from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, conferir

    emitente = EmitenteNFComIn.model_validate(c.emitente())
    documento = DocumentoNFComIn.model_validate(c.documento())
    momento = datetime.fromisoformat(EMISSAO)
    totais = conferir(emitente, documento, dh_emissao=momento, ambiente="homologacao")
    base = {"serie": 1, "numero": 1, "cnf": "1234567", "ambiente": "2", "dh_emissao": momento}
    offline = gerador.Identificacao(**base, tp_emis="2", dh_cont=momento, x_just=JUSTIFICATIVA)
    with pytest.raises(ValueError, match="sign"):
        gerador.gerar(emitente, documento, offline, totais, cuf="43")
    with pytest.raises(ValueError, match="sign"):
        gerador.gerar(
            emitente, documento, gerador.Identificacao(**base), totais, cuf="43", sign=str.upper
        )
    chave, raiz = gerador.gerar(
        emitente, documento, offline, totais, cuf="43", sign=lambda _c: "QUJD"
    )
    assert raiz.findtext("infNFComSupl/qrCodNFCom").endswith(f"{chave}&tpAmb=2&sign=QUJD")
    with pytest.raises(gerador.ErroNFCom, match="tpEmis 3"):
        gerador.montar_chave(
            cuf="43",
            dh_emissao=momento,
            cnpj=c.emitente()["CNPJ"],
            serie=1,
            numero=1,
            cnf="1234567",
            tp_emis="3",
        )
