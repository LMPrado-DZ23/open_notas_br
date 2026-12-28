"""Contingência off-line da NF3e (`tpEmis` 2, MOC NF3e 1.00a Visão Geral §11 e §11.1) pela rota real.

Emissão em `/v1/nf3e/emitir` com `tipo_emissao` 2 e regularização em `/v1/contingencia` (a mesma da NF-e, do CT-e
e do MDF-e): chave com `tpEmis` 2 e o mesmo `cNF` na transmissão, `dhCont`/`xJust` no `ide` (Anexo I, G04 a G08),
QR Code com `sign` (§9.2; G167 e G169), prazo até o fim do primeiro dia útil seguinte à emissão, DANF3E com "EMITIDO
EM CONTINGÊNCIA / Pendente de autorização" na Divisão III (Anexo II §2.7), transmissão posterior sem gerar nada de
novo, prova só do protocolo da chave enviada e resposta atrasada que não desfaz a autorização. PostgreSQL real,
autorizador dublê.
"""

from __future__ import annotations

import base64
import io
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from app.api.v1 import nfe_emissao
from app.contingencia import regras
from app.core.fiscal import FUSO_BRASILIA
from app.core.resiliencia import registro_padrao
from app.nf3e import NS, SCHEMA_PROC, ler_xml, validar_no_schema
from app.nfe.transporte import ErroSefazDefinitivo
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from pypdf import PdfReader

from tests.nf3e_comum import (
    PROTOCOLO,
    AutorizadorFalso,
    com_chave,
    endpoints,
    pedido,
    ret_cons_sit,
    ret_evento,
    ret_nf3e,
)
from tests.test_nf3e_rotas_v1 import _documentos, _outra, _tenant


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture(autouse=True)
async def _endpoints(sessao_db):
    sessao_db.add_all(endpoints())
    await sessao_db.commit()


@pytest.fixture
async def emissor(cliente, sessao_db):
    return await _tenant(cliente, sessao_db, "nf3e-cont-a")


@pytest.fixture
def autorizador(app_teste):
    falso = AutorizadorFalso(
        recepcao=lambda chave: ret_nf3e(chave),
        consulta=lambda chave: ret_cons_sit(chave),
        evento=lambda chave: ret_evento(chave),
    )
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: falso
    return falso


DH_CONT = "2026-12-10T09:30:00-03:00"
JUSTIFICATIVA = "Falha de comunicacao com o autorizador da UF"


def _offline(**extra) -> dict:
    return {
        **pedido(**extra),
        "tipo_emissao": "2",
        "contingencia": {"dh_cont": DH_CONT, "justificativa": JUSTIFICATIVA},
    }


async def _emitir_offline(cliente, emissor, **extra):
    return await cliente.post(
        "/v1/nf3e/emitir", json=_offline(**extra), headers=com_chave(emissor["cabecalho"])
    )


async def _em_contingencia(cliente, emissor) -> str:
    resposta = await _emitir_offline(cliente, emissor)
    assert resposta.status_code == 201, resposta.text
    return resposta.json()["chave"]


async def _transmitir(cliente, emissor, chave: str):
    return await cliente.post(f"/v1/contingencia/{chave}/transmitir", headers=emissor["cabecalho"])


def _texto_pdf(pdf: bytes) -> str:
    return " ".join(
        " ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(pdf)).pages
    )


class TestEmissao:
    async def test_offline_grava_sem_transmitir_com_prazo_e_sign(
        self, cliente, emissor, autorizador
    ) -> None:
        resposta = await _emitir_offline(cliente, emissor)
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        chave = corpo["chave"]
        assert (corpo["situacao"], corpo["cstat"], corpo["autorizado"]) == (
            "contingencia",
            None,
            False,
        )
        assert chave[34] == "2" and chave[20:22] == "66", "tpEmis 2 na chave (Visão Geral §11.2)"
        assert autorizador.chamadas == [], "off-line não vai à rede"
        linha = corpo["contingencia"]
        assert (linha["modelo"], linha["tp_emis"], linha["modalidade"], linha["status"]) == (
            "66",
            "2",
            "off-line",
            "pendente",
        )
        # dhEmi 10/12/2026 (quinta) -> fim de sexta 11/12/2026, horário de Brasília.
        prazo = datetime.fromisoformat(linha["prazo_transmissao"]).astimezone(FUSO_BRASILIA)
        assert prazo.replace(tzinfo=None) == datetime(2026, 12, 11, 23, 59, 59)
        assert linha["justificativa"] == JUSTIFICATIVA
        assert "MOC NF3e 1.00a Visão Geral §11" in linha["fonte"]

        (documento,) = await _documentos()
        nf3e = ler_xml(documento.xml_assinado.encode())
        ide = nf3e.find(f"{{{NS}}}infNF3e/{{{NS}}}ide")
        assert ide.findtext(f"{{{NS}}}tpEmis") == "2"
        assert ide.findtext(f"{{{NS}}}dhCont") == "2026-12-10T09:30:00-03:00"
        assert ide.findtext(f"{{{NS}}}xJust") == JUSTIFICATIVA
        # QR Code: chNF3e, tpAmb e sign = RSA-SHA1 da chave pelo certificado que assina (G167 e G169).
        qrcode = nf3e.findtext(f"{{{NS}}}infNF3eSupl/{{{NS}}}qrCodNF3e")
        parametros = parse_qs(urlsplit(qrcode).query)
        assert parametros["chNF3e"] == [chave] and parametros["tpAmb"] == ["2"]
        publica = x509.load_der_x509_certificate(emissor["cert_der"]).public_key()
        publica.verify(  # type: ignore[union-attr]
            # Lido cru: `parse_qs` trocaria o "+" do Base64 por espaço.
            base64.b64decode(qrcode.split("&sign=", 1)[1]),
            chave.encode(),
            padding.PKCS1v15(),
            hashes.SHA1(),
        )

        listagem = await cliente.get("/v1/contingencia?modelo=66", headers=emissor["cabecalho"])
        assert [item["chave"] for item in listagem.json()] == [chave]
        situacao = await cliente.get(f"/v1/nf3e/{chave}", headers=emissor["cabecalho"])
        assert situacao.json()["situacao"] == "contingencia"

    @pytest.mark.parametrize(
        "corpo",
        [
            {"tipo_emissao": "2"},
            {"contingencia": {"dh_cont": DH_CONT, "justificativa": JUSTIFICATIVA}},
            {
                "tipo_emissao": "2",
                "contingencia": {"dh_cont": DH_CONT, "justificativa": "   curta     "},
            },
        ],
    )
    async def test_dhcont_xjust_so_e_sempre_no_offline(
        self, cliente, emissor, autorizador, corpo
    ) -> None:
        resposta = await cliente.post(
            "/v1/nf3e/emitir", json={**pedido(), **corpo}, headers=com_chave(emissor["cabecalho"])
        )
        assert resposta.status_code == 422, resposta.text
        assert await _documentos() == []

    async def test_entrada_em_contingencia_depois_da_emissao_e_recusada(
        self, cliente, emissor, autorizador
    ) -> None:
        dados = _offline()
        dados["contingencia"]["dh_cont"] = "2026-12-10T10:00:01-03:00"
        resposta = await cliente.post(
            "/v1/nf3e/emitir", json=dados, headers=com_chave(emissor["cabecalho"])
        )
        assert resposta.status_code == 422, resposta.text
        assert "G06 (417)" in resposta.text
        assert await _documentos() == []

    async def test_uf_sem_qrcode_publicado_e_recusada_sem_gravar(
        self, cliente, emissor, autorizador
    ) -> None:
        dados = _offline()
        dados["emit"]["enderEmit"] = {**dados["emit"]["enderEmit"], "UF": "PR", "cMun": "4106902"}
        resposta = await cliente.post(
            "/v1/nf3e/emitir", json=dados, headers=com_chave(emissor["cabecalho"])
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE" and "QR Code" in resposta.text
        assert await _documentos() == []

    async def test_substituicao_nao_sai_offline(self, cliente, emissor, autorizador) -> None:
        chave = "43261211222333000181660010000000011123456710"
        resposta = await _emitir_offline(
            cliente, emissor, finNF3e="2", gSub={"chNF3e": chave, "motSub": "01"}
        )
        assert resposta.status_code == 422, resposta.text
        assert "G08 (419)" in resposta.text

    async def test_danf3e_em_contingencia_no_lugar_do_protocolo(
        self, cliente, emissor, autorizador
    ) -> None:
        chave = await _em_contingencia(cliente, emissor)
        for rota in (f"/v1/contingencia/{chave}/representacao", f"/v1/nf3e/{chave}/pdf"):
            resposta = await cliente.get(rota, headers=emissor["cabecalho"])
            assert resposta.status_code == 200, (rota, resposta.text)
            texto = _texto_pdf(resposta.content)
            assert "EMITIDO EM CONTINGÊNCIA" in texto and "Pendente de autorização" in texto
            assert "Protocolo de autorização" not in texto
            assert "SEM PROTOCOLO DE AUTORIZAÇÃO" not in texto

    def test_modalidade_e_prazo_da_fonte(self) -> None:
        regra = regras.modalidade("66", "2")
        assert regra.transmissao_posterior and regra.exige_justificativa
        sexta = datetime(2026, 12, 11, 15, 0, tzinfo=FUSO_BRASILIA)
        assert regras.prazo_de("66", "2", sexta) == datetime(
            2026, 12, 14, 23, 59, 59, tzinfo=FUSO_BRASILIA
        ), "sexta -> fim da segunda"
        with pytest.raises(regras.ContingenciaInvalida):
            regras.modalidade("66", "7")

    async def test_v2_lista_a_modalidade_offline(self, cliente, emissor) -> None:
        resposta = await cliente.get("/v2/nf3e/contingencia?uf=RS", headers=emissor["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizador_contingencia"] is None
        (modalidade,) = corpo["modalidades"]
        assert (modalidade["tpEmis"], modalidade["capacidade"]) == ("2", "contingencia.offline")
        assert modalidade["no_motor"].startswith("POST /v1/nf3e/emitir com tipo_emissao 2")


class TestTransmissaoPosterior:
    async def test_autorizada_com_a_mesma_chave_e_o_mesmo_xml(
        self, cliente, emissor, autorizador
    ) -> None:
        chave = await _em_contingencia(cliente, emissor)
        (antes,) = await _documentos()
        resposta = await _transmitir(cliente, emissor, chave)
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert (corpo["autorizado"], corpo["cstat"], corpo["protocolo"]) == (True, "100", PROTOCOLO)
        assert corpo["contingencia"]["status"] == "autorizada"
        (servico, enviado) = autorizador.chamadas[0]
        assert servico == "recepcao"
        from tests.nf3e_comum import chave_enviada

        assert chave_enviada(enviado) == chave
        (documento,) = await _documentos()
        assert documento.xml_assinado == antes.xml_assinado, "nada é gerado de novo"
        validar_no_schema(ler_xml(documento.xml_autorizado.encode()), SCHEMA_PROC, rotulo="proc")
        situacao = (await cliente.get(f"/v1/nf3e/{chave}", headers=emissor["cabecalho"])).json()
        assert (situacao["situacao"], situacao["cstat"]) == ("autorizado", "100")
        pdf = await cliente.get(
            f"/v1/contingencia/{chave}/representacao", headers=emissor["cabecalho"]
        )
        texto = _texto_pdf(pdf.content)
        assert "Protocolo de autorização" in texto and "Pendente de autorização" not in texto

        repetida = await _transmitir(cliente, emissor, chave)
        assert repetida.json()["ja_autorizado"] is True
        assert autorizador.servicos() == ["recepcao"], "autorizada não retransmite"

    async def test_rejeitada(self, cliente, emissor, autorizador) -> None:
        chave = await _em_contingencia(cliente, emissor)
        autorizador.respostas["recepcao"] = lambda c: ret_nf3e(
            c,
            "418",
            motivo="Rejeicao: UF do Emitente nao permite emissao Off-line",
            com_protocolo=False,
        )
        corpo = (await _transmitir(cliente, emissor, chave)).json()
        assert (corpo["autorizado"], corpo["cstat"]) == (False, "418")
        assert corpo["contingencia"]["status"] == "rejeitada"
        situacao = (await cliente.get(f"/v1/nf3e/{chave}", headers=emissor["cabecalho"])).json()
        assert (situacao["situacao"], situacao["cstat"]) == ("nao_autorizado", "418")

    async def test_duplicidade_manda_consultar_a_nf3e(self, cliente, emissor, autorizador) -> None:
        chave = await _em_contingencia(cliente, emissor)
        autorizador.respostas["recepcao"] = lambda c: ret_nf3e(
            c, "204", motivo="Rejeicao: Duplicidade de NF3e", com_protocolo=False
        )
        corpo = (await _transmitir(cliente, emissor, chave)).json()
        assert corpo["contingencia"]["status"] == "sem_confirmacao"
        assert corpo["proxima_acao"].endswith(f"POST /v1/nf3e/{chave}/consultar")
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c)
        consultada = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        assert consultada.json()["situacao"] == "autorizado"
        linha = await cliente.get(f"/v1/contingencia/{chave}", headers=emissor["cabecalho"])
        assert linha.json()["status"] == "autorizada"

    @pytest.mark.parametrize("alvo", ["outra_chave", "outro_ambiente"])
    async def test_protocolo_de_outra_nota_nao_autoriza(
        self, cliente, emissor, autorizador, alvo
    ) -> None:
        from tests.test_nf3e_rotas_v1 import _protocolo_de

        chave = await _em_contingencia(cliente, emissor)
        autorizador.respostas["recepcao"] = lambda c: _protocolo_de(alvo, ret_nf3e(c), c)
        corpo = (await _transmitir(cliente, emissor, chave)).json()
        assert (corpo["autorizado"], corpo["protocolo"]) == (False, None)
        # Autorização sem a prova que confere: a NF3e pode estar autorizada, o desfecho é consultar a chave.
        assert corpo["contingencia"]["status"] == "sem_confirmacao"
        assert corpo["proxima_acao"].endswith(f"POST /v1/nf3e/{chave}/consultar")
        (documento,) = await _documentos()
        assert documento.xml_autorizado is None and documento.protocolo is None
        assert _outra(chave) != chave

    @pytest.mark.parametrize(
        "falha", [TimeoutError("caiu"), "fora_do_leiaute"], ids=["queda", "fora_do_leiaute"]
    )
    async def test_sem_resposta_valida_fica_sem_confirmacao(
        self, cliente, emissor, autorizador, falha
    ) -> None:
        chave = await _em_contingencia(cliente, emissor)
        autorizador.respostas["recepcao"] = (
            (lambda c: ret_nf3e(c).replace(b"<cUF>43</cUF>", b"<cUF>99</cUF>"))
            if falha == "fora_do_leiaute"
            else falha
        )
        resposta = await _transmitir(cliente, emissor, chave)
        assert resposta.status_code == 504, resposta.text
        linha = (
            await cliente.get(f"/v1/contingencia/{chave}", headers=emissor["cabecalho"])
        ).json()
        assert linha["status"] == "sem_confirmacao"
        situacao = (await cliente.get(f"/v1/nf3e/{chave}", headers=emissor["cabecalho"])).json()
        assert (situacao["situacao"], situacao["cstat"]) == ("sem_confirmacao", None)

    async def test_fault_fica_sem_confirmacao(self, cliente, emissor, autorizador) -> None:
        """O Fault não prova que a NF3e ficou de fora: 504, e a próxima transmissão consulta antes."""
        chave = await _em_contingencia(cliente, emissor)
        autorizador.respostas["recepcao"] = ErroSefazDefinitivo("SOAP Fault: soap:Receiver")
        resposta = await _transmitir(cliente, emissor, chave)
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        situacao = (await cliente.get(f"/v1/nf3e/{chave}", headers=emissor["cabecalho"])).json()
        assert situacao["situacao"] == "sem_confirmacao"

    async def test_resposta_atrasada_nao_desfaz_a_autorizacao_da_consulta(
        self, cliente, emissor, autorizador
    ) -> None:
        chave = await _em_contingencia(cliente, emissor)
        cabecalho = emissor["cabecalho"]

        async def rede_lenta(c: str) -> bytes:
            consultada = await cliente.post(f"/v1/nf3e/{c}/consultar", headers=cabecalho)
            assert consultada.json()["situacao"] == "autorizado", consultada.text
            return ret_nf3e(c, "228", motivo="Rejeicao: atrasada", com_protocolo=False)

        autorizador.respostas["recepcao"] = rede_lenta
        corpo = (await _transmitir(cliente, emissor, chave)).json()
        assert (corpo["autorizado"], corpo["ja_autorizado"]) == (True, True)
        (documento,) = await _documentos()
        assert (documento.codigo_status, documento.protocolo) == ("100", PROTOCOLO)

    async def test_outro_tenant_nao_transmite(
        self, cliente, emissor, autorizador, sessao_db
    ) -> None:
        chave = await _em_contingencia(cliente, emissor)
        outro = await _tenant(cliente, sessao_db, "nf3e-cont-b")
        resposta = await cliente.post(
            f"/v1/contingencia/{chave}/transmitir", headers=outro["cabecalho"]
        )
        assert resposta.status_code == 404
        assert autorizador.chamadas == []


def test_dia_util_seguinte_pula_o_fim_de_semana() -> None:
    sabado = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    assert regras.fim_do_primeiro_dia_util_seguinte(sabado).date().isoformat() == "2026-12-14"
