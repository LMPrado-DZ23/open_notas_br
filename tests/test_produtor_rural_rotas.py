"""Emitente pessoa física (produtor rural) pelas rotas reais, com transporte falso e e-CPF sintético.

Fontes: NT 2018.001 v1.10 (NF-e) e NT 2023.002 v1.00 da NFC-e ("Emitente Pessoa Física (CPF) com Inscrição Estadual -
NFC-e"); DOC-ICP-04 (ITI) para o CPF no e-CPF, lido por `app.certificates.titular`.

- cadastro `PUT/GET/DELETE /v1/me/produtores-rurais/{serie}`: série 920-969 amarrada a CPF, UF e IE; o CPF volta só
  mascarado e nunca aparece em erro, log ou auditoria;
- emissão `/v1/nfe/emitir`, `/v1/nfce/emitir`, `/v1/nfe/gerar`, `/v1/nfce/gerar` e `/v2/{nfe,nfce}/documentos`:
  sucesso com e-CPF do mesmo CPF; recusa com e-CPF de outro CPF ou com e-CNPJ; queda e repetição sem número novo;
  série sem cadastro; EPEC e SVC recusados com a fonte;
- cancelamento e carta de correção com autor `CPF` no evento (leiauteEvento_v1.00), validados no XSD pelo serviço;
- inutilização recusada para o CPF (NT 2018.001, 6.1 e I02a), em `/v1` e `/v2`;
- isolamento: dois tenants com o mesmo CPF têm contador e documentos próprios; o CPF 472.514.205-03 e o CNPJ
  00.047.251/4205-03 têm as mesmas 14 posições na chave e não se confundem (série, tag e certificado).
"""

from __future__ import annotations

import asyncio
import copy
import logging
import uuid
from datetime import UTC, datetime

import pytest
from app.certificates.titular import OID_DADOS_PF
from app.core.logging import BIBLIOTECAS_QUE_VAZAM_DADO
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.invoice import FiscalDocument
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.produtor_rural import ProdutorRural
from app.nfe import numeracao
from app.nfe.identidade import Identidade, da_chave
from app.nfe.transporte import ErroTransporte
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import BestAvailableEncryption, pkcs12
from lxml import etree
from sqlalchemy import func, select, update

from notasbr.cadastros import dv_cnpj
from tests.contrato_v2_comum import cabecalho, pedido
from tests.icp_sintetica import PADRAO, campo_pf
from tests.nfe_comum import autorizar_enviado, retorno_evento, tenant_com_escopo
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_nfe_emissao_servico import PEDIDO
from tests.test_nfe_rotas_v1_leiaute import _endpoint_nfce

NS = "http://www.portalfiscal.inf.br/nfe"
CPF = "52998224725"
#: O CPF como vai na chave e no contador: 14 posições, com zeros à esquerda.
CPF_NA_CHAVE = CPF.zfill(14)
OUTRO_CPF = "11144477735"
#: CPF cujo "000" + CPF é também um CNPJ válido: as mesmas 14 posições na chave.
CPF_GEMEO = "47251420503"
CNPJ_GEMEO = "000" + CPF_GEMEO
IE = "1234567890"
SERIE = 920
ROTA_CADASTRO = "/v1/me/produtores-rurais"


def pfx_e_cpf(cpf: str = CPF, *, lcr: tuple[str, ...] = ()) -> bytes:
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    certificado = PADRAO.titular(
        chave, cnpj=None, san_valor=campo_pf(cpf), san_oid=OID_DADOS_PF, lcr=lcr
    )
    return pkcs12.serialize_key_and_certificates(
        name=b"e-cpf",
        key=chave,
        cert=certificado,
        cas=[PADRAO.ac],
        encryption_algorithm=BestAvailableEncryption(SENHA),
    )


async def _subir_certificado(cliente, cab: dict, pfx: bytes) -> None:
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", pfx, "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": f"a1-{uuid.uuid4().hex[:6]}"},
        headers=cab,
    )
    assert enviado.status_code in (200, 201), enviado.text
    certificado_id = enviado.json()["id"]
    ativado = await cliente.post(f"/v1/me/certificados/{certificado_id}/ativar", headers=cab)
    assert ativado.status_code in (200, 204), ativado.text


async def _cadastrar(cliente, cab: dict, *, cpf: str = CPF, serie: int = SERIE, ie: str = IE):
    return await cliente.put(
        f"{ROTA_CADASTRO}/{serie}", json={"cpf": cpf, "uf": "GO", "ie": ie}, headers=cab
    )


@pytest.fixture
async def produtor(cliente, tenant_pronto, transporte_falso):
    """Tenant pronto (endpoints GO) com o e-CPF do produtor ativo e a série 920 cadastrada."""
    cab = tenant_pronto["cabecalho"]
    await _subir_certificado(cliente, cab, pfx_e_cpf())
    assert (await _cadastrar(cliente, cab)).status_code == 200
    return tenant_pronto


def _emitente(cpf: str = CPF) -> dict:
    emitente = {k: v for k, v in PEDIDO["emitente"].items() if k != "cnpj"}
    return {**emitente, "cpf": cpf, "ie": IE}


def _v1(cpf: str = CPF, **extra) -> dict:
    return {**copy.deepcopy(PEDIDO), "emitente": _emitente(cpf), "serie": SERIE, **extra}


NFCE = {
    "modelo": "65",
    "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
    "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
}


def _logs_como_no_boot(caplog) -> None:
    """Tudo em DEBUG, menos as bibliotecas que o boot silencia por escreverem o documento inteiro
    (`app.core.logging.BIBLIOTECAS_QUE_VAZAM_DADO`, como `configurar_logging` faz): é o log que sai em produção."""
    caplog.set_level(logging.DEBUG)
    for nome in BIBLIOTECAS_QUE_VAZAM_DADO:
        caplog.set_level(logging.WARNING, logger=nome)


def _sem_cpf(texto: str, *cpfs: str) -> None:
    for cpf in cpfs or (CPF,):
        assert cpf not in texto
        assert f"{cpf[:3]}.{cpf[3:6]}.{cpf[6:9]}-{cpf[9:]}" not in texto


def _chave(resposta) -> str:
    return resposta.json()["chave"]


# ------------------------------------------------------------------ cadastro


class TestCadastro:
    async def test_grava_lista_e_apaga_com_cpf_mascarado(
        self, cliente, tenant_pronto, caplog, sessao_db
    ):
        _logs_como_no_boot(caplog)
        cab = tenant_pronto["cabecalho"]
        gravado = await _cadastrar(cliente, cab)
        assert gravado.status_code == 200, gravado.text
        assert gravado.json()["cpf_mascarado"] == "***.982.247-**"
        assert gravado.json()["serie"] == SERIE
        listado = await cliente.get(ROTA_CADASTRO, headers=cab)
        assert [p["serie"] for p in listado.json()] == [SERIE]
        _sem_cpf(gravado.text + listado.text + caplog.text)
        trilha = (await sessao_db.scalars(select(AuditoriaEvento))).all()
        _sem_cpf(repr([(e.recurso_id, e.detalhe) for e in trilha]))
        assert (await cliente.delete(f"{ROTA_CADASTRO}/{SERIE}", headers=cab)).status_code == 204
        assert (await cliente.delete(f"{ROTA_CADASTRO}/{SERIE}", headers=cab)).status_code == 204
        assert (await cliente.get(ROTA_CADASTRO, headers=cab)).json() == []

    async def test_serie_nunca_numerada_troca_o_emitente(self, cliente, tenant_pronto, sessao_db):
        """Sem número reservado nem documento, a série ainda pode mudar de dono (e ser apagada, acima)."""
        cab = tenant_pronto["cabecalho"]
        await _cadastrar(cliente, cab)
        trocado = await _cadastrar(cliente, cab, cpf=OUTRO_CPF, ie="987654321")
        assert trocado.json()["cpf_mascarado"] == "***.444.777-**"
        sessao_db.expire_all()
        assert await sessao_db.scalar(select(func.count()).select_from(ProdutorRural)) == 1
        registro = await sessao_db.scalar(select(ProdutorRural))
        _sem_cpf(repr(registro), OUTRO_CPF)
        assert repr(registro).endswith(f"/{SERIE}>")

    @pytest.mark.parametrize(
        ("corpo", "campo"),
        [
            ({"cpf": CPF[:-1] + "0", "uf": "GO", "ie": IE}, "cpf"),
            ({"cpf": "1234", "uf": "GO", "ie": IE}, "cpf"),
            ({"cpf": CPF, "uf": "XX", "ie": IE}, "uf"),
            ({"cpf": CPF, "uf": "GO", "ie": "ISENTO"}, "ie"),
            ({"cpf": CPF, "uf": "GO", "ie": "ABC"}, "ie"),
        ],
    )
    async def test_recusa_sem_ecoar_o_valor(self, cliente, tenant_pronto, caplog, corpo, campo):
        _logs_como_no_boot(caplog)
        resposta = await cliente.put(
            f"{ROTA_CADASTRO}/{SERIE}", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422
        assert [e["campo"] for e in resposta.json()["detalhes"]] == [campo]
        _sem_cpf(resposta.text + caplog.text, corpo["cpf"])

    @pytest.mark.parametrize("serie", [919, 970, 1])
    async def test_serie_fora_de_920_a_969(self, cliente, tenant_pronto, serie):
        assert (
            await _cadastrar(cliente, tenant_pronto["cabecalho"], serie=serie)
        ).status_code == 422

    async def test_outro_tenant_nao_ve_nem_apaga(self, cliente, tenant_pronto, sessao_db):
        await _cadastrar(cliente, tenant_pronto["cabecalho"])
        outro = await tenant_com_escopo(cliente)
        assert (await cliente.get(ROTA_CADASTRO, headers=outro["cabecalho"])).json() == []
        await cliente.delete(f"{ROTA_CADASTRO}/{SERIE}", headers=outro["cabecalho"])
        sessao_db.expire_all()
        assert await sessao_db.scalar(select(func.count()).select_from(ProdutorRural)) == 1


# ------------------------------------------------------------------ emissão v1


class TestEmissaoV1:
    async def test_erro_de_validacao_nao_ecoa_o_cpf(self, cliente, produtor, caplog):
        _logs_como_no_boot(caplog)
        com_os_dois = _v1()
        com_os_dois["emitente"]["cnpj"] = PEDIDO["emitente"]["cnpj"]
        for rota, corpo in (
            ("/v1/nfe/gerar", com_os_dois),
            ("/v1/nfce/gerar", {**com_os_dois, **NFCE}),
        ):
            resposta = await cliente.post(rota, json=corpo, headers=produtor["cabecalho"])
            assert resposta.status_code == 422
            _sem_cpf(resposta.text + caplog.text)
        v2 = pedido(emitente={**_emitente(), "cnpj": PEDIDO["emitente"]["cnpj"]}, serie=SERIE)
        resposta = await cliente.post(
            "/v2/nfe/documentos", json=v2, headers=cabecalho(produtor["cabecalho"], v2)
        )
        assert resposta.status_code == 422
        _sem_cpf(resposta.text)

    async def test_nfe_autorizada_com_e_cpf_e_cpf_na_chave(
        self, cliente, produtor, transporte_falso, caplog
    ):
        _logs_como_no_boot(caplog)
        transporte_falso["impl"] = autorizar_enviado
        resposta = await cliente.post(
            "/v1/nfe/emitir",
            json=_v1(),
            headers={**produtor["cabecalho"], "Idempotency-Key": "pf-emite-0001"},
        )
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["autorizada"] is True and corpo["cstat"] == "100"
        chave = corpo["chave"]
        assert chave[6:20] == CPF.zfill(14) and chave[22:25] == "920"
        assert da_chave(chave) == Identidade("CPF", CPF)
        assert f"<emit><CPF>{CPF}</CPF>" in corpo["xml_autorizado"]
        _sem_cpf(caplog.text)

    async def test_repeticao_devolve_o_mesmo_documento(self, cliente, produtor, transporte_falso):
        transporte_falso["impl"] = autorizar_enviado
        cab = {**produtor["cabecalho"], "Idempotency-Key": "pf-repete-01"}
        primeira = await cliente.post("/v1/nfe/emitir", json=_v1(), headers=cab)
        segunda = await cliente.post("/v1/nfe/emitir", json=_v1(), headers=cab)
        assert segunda.json()["ja_existia"] is True
        assert _chave(segunda) == _chave(primeira)

    async def test_queda_nao_queima_outro_numero(
        self, cliente, produtor, transporte_falso, sessao_db
    ):
        async def cair(**_):
            raise ErroTransporte("queda simulada")

        transporte_falso["impl"] = cair
        cab = {**produtor["cabecalho"], "Idempotency-Key": "pf-queda-0001"}
        caiu = await cliente.post("/v1/nfe/emitir", json=_v1(), headers=cab)
        assert caiu.status_code == 504, caiu.text
        assert (await cliente.post("/v1/nfe/emitir", json=_v1(), headers=cab)).status_code == 504
        sessao_db.expire_all()
        numeros = (await sessao_db.scalars(select(FiscalDocument.numero))).all()
        assert numeros == ["1"]

    async def test_nfce_autorizada_com_e_cpf(self, cliente, produtor, transporte_falso, sessao_db):
        await _endpoint_nfce(sessao_db)
        transporte_falso["impl"] = autorizar_enviado
        resposta = await cliente.post(
            "/v1/nfce/emitir",
            json=_v1(**NFCE),
            headers={**produtor["cabecalho"], "Idempotency-Key": "pf-nfce-0001"},
        )
        assert resposta.status_code == 201, resposta.text
        chave = _chave(resposta)
        assert chave[20:22] == "65" and chave[6:20] == CPF.zfill(14)

    @pytest.mark.parametrize("rota", ["/v1/nfe/gerar", "/v1/nfce/gerar"])
    async def test_gerar_assina_com_e_cpf(self, cliente, produtor, rota):
        corpo = _v1(**NFCE) if "nfce" in rota else _v1()
        resposta = await cliente.post(rota, json=corpo, headers=produtor["cabecalho"])
        assert resposta.status_code == 201, resposta.text
        assert f"<emit><CPF>{CPF}</CPF>" in resposta.json()["xml"]
        assert f"<serie>{SERIE}</serie>" in resposta.json()["xml"]

    async def test_e_cpf_de_outro_cpf_e_recusado(
        self, cliente, produtor, transporte_falso, caplog, sessao_db
    ):
        _logs_como_no_boot(caplog)
        await _subir_certificado(cliente, produtor["cabecalho"], pfx_e_cpf(OUTRO_CPF))
        resposta = await cliente.post(
            "/v1/nfe/emitir",
            json=_v1(),
            headers={**produtor["cabecalho"], "Idempotency-Key": "pf-outro-0001"},
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "CERTIFICADO_CPF_DIVERGENTE"
        _sem_cpf(resposta.text + caplog.text, CPF, OUTRO_CPF)

    async def test_e_cnpj_nao_assina_pelo_cpf(self, cliente, produtor, transporte_falso):
        await _subir_certificado(cliente, produtor["cabecalho"], gerar_pfx())
        resposta = await cliente.post("/v1/nfe/gerar", json=_v1(), headers=produtor["cabecalho"])
        assert resposta.json()["codigo"] == "CERTIFICADO_CPF_DIVERGENTE"
        assert "pessoa jurídica" in resposta.json()["detail"]

    @pytest.mark.parametrize(
        ("rota", "extra", "idempotente"),
        [
            ("/v1/nfe/emitir", {}, True),
            ("/v1/nfe/gerar", {}, False),
            ("/v1/nfce/emitir", NFCE, True),
            ("/v1/nfce/gerar", NFCE, False),
        ],
    )
    async def test_serie_sem_cadastro_e_recusada_antes_de_numerar(
        self, cliente, produtor, sessao_db, caplog, rota, extra, idempotente
    ):
        _logs_como_no_boot(caplog)
        cab = {
            **produtor["cabecalho"],
            **({"Idempotency-Key": "pf-sem-cadastro"} if idempotente else {}),
        }
        await _endpoint_nfce(sessao_db)
        resposta = await cliente.post(rota, json={**_v1(**extra), "serie": 921}, headers=cab)
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "EMITENTE_CPF_NAO_CADASTRADO"
        outro = await cliente.post(rota, json=_v1(OUTRO_CPF, **extra), headers=cab)
        assert outro.json()["codigo"] == "EMITENTE_CPF_NAO_CADASTRADO"
        _sem_cpf(resposta.text + outro.text + caplog.text, CPF, OUTRO_CPF)
        sessao_db.expire_all()
        assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 0

    @pytest.mark.parametrize(("tipo", "fonte"), [("4", "13.1"), ("6", "2.4.4"), ("7", "2.4.4")])
    async def test_epec_e_svc_recusados_com_a_fonte(self, cliente, produtor, tipo, fonte):
        corpo = _v1(
            tipo_emissao=tipo,
            contingencia={
                "dh_cont": "2026-12-10T10:00:00-03:00",
                "justificativa": "Autorizador fora do ar ha horas",
            },
        )
        resposta = await cliente.post(
            "/v1/nfe/emitir",
            json=corpo,
            headers={**produtor["cabecalho"], "Idempotency-Key": f"pf-cont-{tipo}"},
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "EMITENTE_CPF_NAO_SUPORTADO"
        assert fonte in resposta.json()["fonte"]

    @pytest.mark.parametrize("rota", ["/v1/nfce/gerar", "/v1/nfce/emitir"])
    async def test_epec_da_nfce_recusado_com_a_fonte(self, cliente, produtor, rota):
        """O motivo é o emitente ser pessoa física, não a falta do serviço de EPEC na UF."""
        corpo = _v1(
            **NFCE,
            tipo_emissao="4",
            contingencia={
                "dh_cont": datetime.now(UTC).isoformat(timespec="seconds"),
                "justificativa": "Autorizador fora do ar ha horas",
            },
        )
        # SP é a única UF com EPEC da NFC-e: nas outras o pedido cai antes, pela UF.
        corpo["emitente"] |= {"uf": "SP", "codigo_municipio": "3550308", "cep": "01017911"}
        resposta = await cliente.post(
            rota, json=corpo, headers={**produtor["cabecalho"], "Idempotency-Key": "pf-epec-65"}
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "EMITENTE_CPF_NAO_SUPORTADO"
        assert "13.1" in resposta.json()["fonte"]


# ------------------------------------------------------------------ eventos e inutilização


def _autor(corpo: bytes) -> tuple[str | None, str | None]:
    raiz = etree.fromstring(corpo)
    inf = raiz.find(f".//{{{NS}}}infEvento")
    assert inf is not None
    return inf.findtext(f"{{{NS}}}CPF"), inf.findtext(f"{{{NS}}}CNPJ")


class TestEventos:
    @pytest.mark.parametrize(
        ("caminho", "corpo", "tipo"),
        [
            ("cancelar", {"justificativa": "Venda desfeita pelo comprador no balcao"}, "110111"),
            ("carta-correcao", {"correcao": "Corrigir a descricao do produto vendido"}, "110110"),
        ],
    )
    async def test_evento_v1_tem_autor_cpf(
        self, cliente, produtor, transporte_falso, caminho, corpo, tipo
    ):
        transporte_falso["impl"] = autorizar_enviado
        emitida = await cliente.post(
            "/v1/nfe/emitir",
            json=_v1(),
            headers={**produtor["cabecalho"], "Idempotency-Key": f"pf-ev-{tipo}"},
        )
        chave = _chave(emitida)
        enviados: list[bytes] = []

        async def registrar(*, url, corpo, timeout_s):
            enviados.append(corpo)
            return retorno_evento(chave=chave, tipo=tipo)

        transporte_falso["impl"] = registrar
        resposta = await cliente.post(
            f"/v1/nfe/{chave}/{caminho}", json=corpo, headers=produtor["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        assert _autor(enviados[0]) == (CPF, None)

    async def test_evento_com_e_cpf_de_outro_cpf_e_recusado(
        self, cliente, produtor, transporte_falso
    ):
        transporte_falso["impl"] = autorizar_enviado
        emitida = await cliente.post(
            "/v1/nfe/emitir",
            json=_v1(),
            headers={**produtor["cabecalho"], "Idempotency-Key": "pf-ev-outro"},
        )
        await _subir_certificado(cliente, produtor["cabecalho"], pfx_e_cpf(OUTRO_CPF))
        resposta = await cliente.post(
            f"/v1/nfe/{_chave(emitida)}/cancelar",
            json={"justificativa": "Venda desfeita pelo comprador no balcao"},
            headers=produtor["cabecalho"],
        )
        assert resposta.json()["codigo"] == "CERTIFICADO_CPF_DIVERGENTE"

    async def test_inutilizacao_v1_recusada(self, cliente, produtor):
        resposta = await cliente.post(
            "/v1/nfe/inutilizacao",
            json={
                "uf": "GO",
                "ano": "26",
                "modelo": "55",
                "serie": SERIE,
                "numero_inicial": 1,
                "numero_final": 1,
                "justificativa": "Numeracao pulada por falha do sistema",
                "ambiente": "homologacao",
            },
            headers=produtor["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "EMITENTE_CPF_NAO_SUPORTADO"
        assert "6.1" in resposta.json()["fonte"]


# ------------------------------------------------------------------ v2


class TestV2:
    @pytest.mark.parametrize("modelo", ["nfe", "nfce"])
    async def test_v2_autoriza_em_simulacao(self, cliente, produtor, modelo, caplog):
        _logs_como_no_boot(caplog)
        extra = (
            {"nfce": {k: v for k, v in NFCE.items() if k != "modelo"}} if modelo == "nfce" else {}
        )
        emitente = {**_emitente(), "ie": IE}
        corpo = pedido(emitente=emitente, serie=SERIE, **extra)
        resposta = await cliente.post(
            f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(produtor["cabecalho"], corpo)
        )
        assert resposta.status_code == 201, resposta.text
        doc = resposta.json()
        assert doc["estado"] == "autorizado"
        assert doc["chave"][6:20] == CPF.zfill(14) and doc["serie"] == SERIE
        _sem_cpf(caplog.text)

    async def test_v2_cancela_com_autor_cpf(self, cliente, produtor):
        corpo = pedido(emitente=_emitente(), serie=SERIE)
        cab = cabecalho(produtor["cabecalho"], corpo)
        assert (
            await cliente.post("/v2/nfe/documentos", json=corpo, headers=cab)
        ).status_code == 201
        evento = {
            "tipo": "cancelamento",
            "idempotencia": "cancela-pf",
            "dados": {"justificativa": "Venda desfeita pelo comprador no balcao"},
        }
        resposta = await cliente.post(
            f"/v2/nfe/documentos/{corpo['referencia']}/eventos",
            json=evento,
            headers=produtor["cabecalho"],
        )
        assert resposta.status_code in (200, 201), resposta.text
        assert resposta.json()["estado"] == "registrado"
        # O XML do evento, lido pela rota: o autor é o CPF do produtor, nunca um CNPJ.
        xml = await cliente.get(
            f"/v2/nfe/documentos/{corpo['referencia']}/eventos/cancelamento/1/xml",
            headers=produtor["cabecalho"],
        )
        assert xml.status_code == 200, xml.text
        assert _autor(xml.content) == (CPF, None)

    async def test_v2_e_cnpj_nao_assina_pelo_cpf(self, cliente, produtor):
        await _subir_certificado(cliente, produtor["cabecalho"], gerar_pfx())
        corpo = pedido(emitente=_emitente(), serie=SERIE)
        resposta = await cliente.post(
            "/v2/nfe/documentos", json=corpo, headers=cabecalho(produtor["cabecalho"], corpo)
        )
        assert resposta.json()["codigo"] == "CERTIFICADO_CPF_DIVERGENTE"

    async def test_v2_inutilizacao_recusada(self, cliente, produtor):
        resposta = await cliente.post(
            "/v2/nfe/inutilizacoes",
            json={
                "referencia": uuid.uuid4().hex,
                "ambiente": "simulacao",
                "uf": "GO",
                "serie": SERIE,
                "numero_inicial": 1,
                "numero_final": 1,
                "justificativa": "Numeracao pulada por falha do sistema",
            },
            headers=produtor["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "EMITENTE_CPF_NAO_SUPORTADO"


# ------------------------------------------------------------------ isolamento


class TestIsolamento:
    async def test_dois_tenants_com_o_mesmo_cpf_tem_numeracao_e_documentos_proprios(
        self, cliente, produtor, transporte_falso, sessao_db
    ):
        transporte_falso["impl"] = autorizar_enviado
        outro = await tenant_com_escopo(cliente)
        await _subir_certificado(cliente, outro["cabecalho"], pfx_e_cpf())
        await _cadastrar(cliente, outro["cabecalho"])
        a = await cliente.post("/v1/nfe/gerar", json=_v1(), headers=produtor["cabecalho"])
        b = await cliente.post("/v1/nfe/gerar", json=_v1(), headers=outro["cabecalho"])
        assert a.status_code == b.status_code == 201
        corpo = pedido(emitente=_emitente(), serie=SERIE)
        emitido = await cliente.post(
            "/v2/nfe/documentos", json=corpo, headers=cabecalho(produtor["cabecalho"], corpo)
        )
        alheio = await cliente.get(
            f"/v2/nfe/documentos/{corpo['referencia']}", headers=outro["cabecalho"]
        )
        assert emitido.status_code == 201 and alheio.status_code == 404
        corpo_b = pedido(emitente=_emitente(), serie=SERIE)
        do_outro = await cliente.post(
            "/v2/nfe/documentos", json=corpo_b, headers=cabecalho(outro["cabecalho"], corpo_b)
        )
        assert do_outro.json()["numero"] == emitido.json()["numero"] == 1

    async def test_cpf_e_cnpj_com_as_mesmas_14_posicoes_nao_se_confundem(
        self, cliente, tenant_pronto
    ):
        cab = tenant_pronto["cabecalho"]
        await _cadastrar(cliente, cab, cpf=CPF_GEMEO)
        await _subir_certificado(cliente, cab, gerar_pfx(cnpj=CNPJ_GEMEO))
        # e-CNPJ de mesmas 14 posições não assina pelo CPF...
        recusado = await cliente.post("/v1/nfe/gerar", json=_v1(CPF_GEMEO), headers=cab)
        assert recusado.json()["codigo"] == "CERTIFICADO_CPF_DIVERGENTE"
        # ...e o e-CPF não assina pelo CNPJ.
        await _subir_certificado(cliente, cab, pfx_e_cpf(CPF_GEMEO))
        pj = {**copy.deepcopy(PEDIDO), "emitente": {**PEDIDO["emitente"], "cnpj": CNPJ_GEMEO}}
        corpo = pedido(emitente=pj["emitente"])
        resposta = await cliente.post(
            "/v2/nfe/documentos", json=corpo, headers=cabecalho(cab, corpo)
        )
        assert resposta.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
        assert "pessoa física" in resposta.json()["detail"]
        gerada = await cliente.post("/v1/nfe/gerar", json=_v1(CPF_GEMEO), headers=cab)
        chave_cpf = _chave(gerada)
        assert chave_cpf[6:20] == CNPJ_GEMEO
        assert da_chave(chave_cpf) == Identidade("CPF", CPF_GEMEO)
        assert da_chave(chave_cpf[:22] + "001" + chave_cpf[25:]) == Identidade("CNPJ", CNPJ_GEMEO)

    async def test_cnpj_com_letras_e_cpf_convivem_no_mesmo_tenant(self, cliente, tenant_pronto):
        """NT 2025.001: a base do CNPJ pode ter letras. O e-CNPJ de letras assina pela base dele, não assina pelo CPF, e
        o e-CPF não assina por ele."""
        alfa, filial = "12ABC34501DE35", "12ABC345" + "0002" + dv_cnpj("12ABC3450002")
        cab = tenant_pronto["cabecalho"]
        await _cadastrar(cliente, cab)
        pj = pedido(emitente={**PEDIDO["emitente"], "cnpj": filial})
        await _subir_certificado(cliente, cab, gerar_pfx(cnpj=alfa))
        emitida = await cliente.post("/v2/nfe/documentos", json=pj, headers=cabecalho(cab, pj))
        assert emitida.status_code == 201, emitida.text
        assert da_chave(emitida.json()["chave"]) == Identidade("CNPJ", filial)
        recusado = await cliente.post("/v1/nfe/gerar", json=_v1(), headers=cab)
        assert recusado.json()["codigo"] == "CERTIFICADO_CPF_DIVERGENTE"
        await _subir_certificado(cliente, cab, pfx_e_cpf())
        outra = pedido(emitente={**PEDIDO["emitente"], "cnpj": alfa})
        recusada = await cliente.post(
            "/v2/nfe/documentos", json=outra, headers=cabecalho(cab, outra)
        )
        assert recusada.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
        assert (await cliente.post("/v1/nfe/gerar", json=_v1(), headers=cab)).status_code == 201

    async def test_qrcode_v2_recusado_para_o_cpf_sem_gastar_numero(
        self, cliente, produtor, sessao_db
    ):
        """O registry da UF diz que só o QR Code v3 aceita emitente pessoa física."""
        for rota in ("/v1/nfce/gerar", "/v1/nfce/emitir"):
            resposta = await cliente.post(
                rota,
                json=_v1(**NFCE, versao_qrcode="2"),
                headers={**produtor["cabecalho"], "Idempotency-Key": "pf-qr-v2-01"},
            )
            assert resposta.status_code == 422, resposta.text
            assert "pessoa física" in resposta.json()["detail"]
        tenant = uuid.UUID(produtor["tenant"]["id"])
        assert (
            await numeracao.proximo(
                sessao_db, tenant, emitente=CPF_NA_CHAVE, ambiente="2", serie=SERIE, modelo=65
            )
            == 1
        )


# ------------------------------------------------------------------ série numerada não muda de dono


async def _reservar_sem_documento(sessao_db, tenant_id: str, modelo: int) -> None:
    await numeracao.reservar(
        sessao_db,
        uuid.UUID(tenant_id),
        emitente=CPF_NA_CHAVE,
        ambiente="2",
        serie=SERIE,
        modelo=modelo,
    )
    await sessao_db.commit()


async def _vinculo(sessao_db, tenant_id: str) -> tuple[str, str, str] | None:
    sessao_db.expire_all()
    registro = await sessao_db.scalar(
        select(ProdutorRural).where(
            ProdutorRural.tenant_id == uuid.UUID(tenant_id), ProdutorRural.serie == SERIE
        )
    )
    return None if registro is None else (registro.cpf, registro.uf, registro.ie)


class TestSerieNumerada:
    @pytest.mark.parametrize("modelo", [55, 65])
    async def test_numero_reservado_sem_documento_trava_troca_e_exclusao(
        self, cliente, produtor, sessao_db, caplog, modelo
    ):
        _logs_como_no_boot(caplog)
        cab = produtor["cabecalho"]
        await _reservar_sem_documento(sessao_db, produtor["tenant"]["id"], modelo)
        for corpo in (
            {"cpf": OUTRO_CPF, "uf": "GO", "ie": IE},
            {"cpf": CPF, "uf": "GO", "ie": "987654321"},
            {"cpf": CPF, "uf": "MT", "ie": IE},
        ):
            recusado = await cliente.put(f"{ROTA_CADASTRO}/{SERIE}", json=corpo, headers=cab)
            assert recusado.status_code == 409, recusado.text
            assert recusado.json()["codigo"] == "SERIE_DO_PRODUTOR_EM_USO"
            _sem_cpf(recusado.text, CPF, OUTRO_CPF)
        apagar = await cliente.delete(f"{ROTA_CADASTRO}/{SERIE}", headers=cab)
        assert apagar.status_code == 409
        assert apagar.json()["codigo"] == "SERIE_DO_PRODUTOR_EM_USO"
        assert await _vinculo(sessao_db, produtor["tenant"]["id"]) == (CPF, "GO", IE)
        # O mesmo cadastro de novo continua idempotente.
        igual = await _cadastrar(cliente, cab)
        assert igual.status_code == 200 and igual.json()["cpf_mascarado"] == "***.982.247-**"
        _sem_cpf(caplog.text, CPF, CPF_GEMEO)

    async def test_documento_trava_mesmo_com_contador_zerado(
        self, cliente, produtor, transporte_falso, sessao_db
    ):
        transporte_falso["impl"] = autorizar_enviado
        emitida = await cliente.post(
            "/v1/nfe/emitir",
            json=_v1(),
            headers={**produtor["cabecalho"], "Idempotency-Key": "pf-doc-trava-1"},
        )
        assert emitida.status_code == 201, emitida.text
        await sessao_db.execute(
            update(NumeracaoIdentidade)
            .where(NumeracaoIdentidade.tenant_id == uuid.UUID(produtor["tenant"]["id"]))
            .values(proximo_numero=1)
        )
        await sessao_db.commit()
        cab = produtor["cabecalho"]
        assert (await _cadastrar(cliente, cab, cpf=OUTRO_CPF)).status_code == 409
        assert (await cliente.delete(f"{ROTA_CADASTRO}/{SERIE}", headers=cab)).status_code == 409

    async def test_outro_tenant_com_a_mesma_serie_nao_interfere(self, cliente, produtor, sessao_db):
        await _reservar_sem_documento(sessao_db, produtor["tenant"]["id"], 55)
        outro = await tenant_com_escopo(cliente)
        assert (await _cadastrar(cliente, outro["cabecalho"])).status_code == 200
        trocado = await _cadastrar(cliente, outro["cabecalho"], cpf=OUTRO_CPF)
        assert trocado.status_code == 200
        assert (
            await cliente.delete(f"{ROTA_CADASTRO}/{SERIE}", headers=outro["cabecalho"])
        ).status_code == 204
        assert await _vinculo(sessao_db, produtor["tenant"]["id"]) == (CPF, "GO", IE)

    async def test_corrida_entre_troca_e_emissao_nunca_numera_para_outro_cpf(
        self, cliente, produtor, transporte_falso, sessao_db
    ):
        """PUT de troca e emissão ao mesmo tempo, no banco real: ou a troca vem antes (e a emissão do CPF antigo é
        recusada sem número), ou a emissão reserva antes (e a troca recebe 409). Nunca os dois passam."""
        transporte_falso["impl"] = autorizar_enviado
        cab = produtor["cabecalho"]
        for rodada in range(4):
            emissao_req = cliente.post(
                "/v1/nfe/emitir",
                json=_v1(),
                headers={**cab, "Idempotency-Key": f"pf-corrida-{rodada:04d}"},
            )
            troca_req = _cadastrar(cliente, cab, cpf=OUTRO_CPF)
            emitida, troca = await asyncio.gather(emissao_req, troca_req)
            assert (emitida.status_code == 201) != (troca.status_code == 200), (
                emitida.text,
                troca.text,
            )
            if troca.status_code == 200:
                assert emitida.json()["codigo"] == "EMITENTE_CPF_NAO_CADASTRADO"
                # Volta o dono para a próxima rodada (série ainda sem número).
                assert (await _cadastrar(cliente, cab)).status_code == 200
            else:
                assert troca.json()["codigo"] == "SERIE_DO_PRODUTOR_EM_USO"
                break
        sessao_db.expire_all()
        documentos = (await sessao_db.scalars(select(FiscalDocument.xml_assinado))).all()
        assert all(f"<CPF>{CPF}</CPF>" in (xml or "") for xml in documentos)
        assert await _vinculo(sessao_db, produtor["tenant"]["id"]) == (CPF, "GO", IE)


class TestTravaDaNumeracao:
    async def test_troca_espera_a_reserva_em_andamento_e_recusa(self, cliente, produtor, sessao_db):
        """Determinístico: a emissão (outra conexão) passou na conferência do cadastro e reservou o número, mas ainda
        não fez commit. A troca da série espera a mesma trava e, quando a reserva fecha, recebe 409."""
        from app.db.session import obter_sessionmaker
        from app.nfe.identidade import exigir_emitente_pf

        tenant = uuid.UUID(produtor["tenant"]["id"])
        async with obter_sessionmaker()() as emissao:
            await exigir_emitente_pf(
                emissao, tenant, cpf=CPF, uf="GO", ie=IE, serie=SERIE, tipo_emissao="1", modelo=55
            )
            await numeracao.reservar(
                emissao, tenant, emitente=CPF_NA_CHAVE, ambiente="2", serie=SERIE, modelo=55
            )
            troca = asyncio.create_task(_cadastrar(cliente, produtor["cabecalho"], cpf=OUTRO_CPF))
            await asyncio.wait({troca}, timeout=1.0)
            assert not troca.done(), "a troca não esperou a trava da numeração"
            await emissao.commit()
        resposta = await troca
        assert resposta.status_code == 409, resposta.text
        assert await _vinculo(sessao_db, produtor["tenant"]["id"]) == (CPF, "GO", IE)

    async def test_emissao_espera_a_troca_em_andamento_e_e_recusada(
        self, cliente, produtor, sessao_db
    ):
        """O outro sentido: a troca segura a trava (série sem número) e muda o dono; a emissão do CPF antigo, que
        esperava, é recusada e nada é numerado."""
        from app.db.session import obter_sessionmaker
        from app.nfe.identidade import exigir_emitente_pf
        from app.nfe.numeracao import travar_serie_de_cpf

        tenant = uuid.UUID(produtor["tenant"]["id"])
        async with obter_sessionmaker()() as troca:
            await travar_serie_de_cpf(troca, tenant, SERIE)

            async def emitir():
                async with obter_sessionmaker()() as emissao:
                    await exigir_emitente_pf(
                        emissao,
                        tenant,
                        cpf=CPF,
                        uf="GO",
                        ie=IE,
                        serie=SERIE,
                        tipo_emissao="1",
                        modelo=55,
                    )

            tarefa = asyncio.create_task(emitir())
            await asyncio.wait({tarefa}, timeout=1.0)
            assert not tarefa.done(), "a emissão não esperou a trava da troca"
            await troca.execute(
                update(ProdutorRural)
                .where(ProdutorRural.tenant_id == tenant, ProdutorRural.serie == SERIE)
                .values(cpf=OUTRO_CPF)
            )
            await troca.commit()
        with pytest.raises(Exception, match="cadastrada para outro"):
            await tarefa
        sessao_db.expire_all()
        assert (
            await numeracao.proximo(
                sessao_db, tenant, emitente=CPF_NA_CHAVE, ambiente="2", serie=SERIE, modelo=55
            )
            == 1
        )


# ------------------------------------------------------------------ nada travado enquanto a LCR não responde


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_serie_nao_fica_travada_enquanto_o_certificado_espera_a_lcr(
    cliente, produtor, transporte_falso, sessao_db, rede_sem_trava, monkeypatch, modelo
):
    """Abrir o e-CPF confere a revogação e pode esperar a LCR pela rede. A trava da numeração da série só entra
    depois: um servidor de LCR lento não pode parar a emissão nem o cadastro da série."""
    from app.certificates import conferencia, revogacao

    from tests.rede_sem_trava import _SemCache

    monkeypatch.setattr(conferencia, "_cache", _SemCache())
    monkeypatch.setattr(revogacao, "_cache", _SemCache())
    await _subir_certificado(
        cliente, produtor["cabecalho"], pfx_e_cpf(lcr=("http://lcr.example.invalid/ac.crl",))
    )
    await _endpoint_nfce(sessao_db)
    transporte_falso["impl"] = autorizar_enviado
    cab = produtor["cabecalho"]
    extra = NFCE if modelo == "nfce" else {}
    v2 = pedido(
        emitente=_emitente(),
        serie=SERIE,
        **({"nfce": {k: v for k, v in NFCE.items() if k != "modelo"}} if extra else {}),
    )
    chamadas = [
        (f"/v1/{modelo}/gerar", _v1(**extra), cab),
        (f"/v1/{modelo}/emitir", _v1(**extra), {**cab, "Idempotency-Key": "pf-lcr-0001"}),
        (f"/v2/{modelo}/documentos", v2, cabecalho(cab, v2)),
    ]
    if extra:
        off_line = _v1(
            **extra,
            tipo_emissao="9",
            contingencia={
                "dh_cont": datetime.now(UTC).isoformat(timespec="seconds"),
                "justificativa": "Autorizador sem resposta nesta manhã",
            },
        )
        chamadas.append(
            (f"/v1/{modelo}/emitir", off_line, {**cab, "Idempotency-Key": "pf-lcr-0002"})
        )
    antes = rede_sem_trava.conferencias
    for rota, corpo, cabecalhos in chamadas:
        resposta = await cliente.post(rota, json=corpo, headers=cabecalhos)
        assert resposta.status_code == 201, (rota, resposta.text)
    assert rede_sem_trava.conferencias - antes >= len(chamadas)
    na_lcr = [aviso for chave, aviso in rede_sem_trava.avisos.items() if chave.startswith("LCR")]
    assert not [aviso for aviso in na_lcr if NumeracaoIdentidade.__tablename__ in aviso], na_lcr


# ------------------------------------------------------------------ tpEmis por lista do que é aceito


@pytest.mark.parametrize(
    ("tipo", "modelo"),
    [("2", 55), ("3", 55), ("5", 55), ("8", 55), ("9", 55), ("4", 65), ("1", 57)],
)
async def test_tpemis_fora_da_lista_e_recusado_mesmo_fora_do_esquema(
    tipo, modelo, sessao_db, tenant_id
):
    from app.core.catalogo_erros import ErroDeCliente
    from app.nfe.identidade import exigir_emitente_pf

    with pytest.raises(ErroDeCliente) as erro:
        await exigir_emitente_pf(
            sessao_db,
            tenant_id,
            cpf=CPF,
            uf="GO",
            ie=IE,
            serie=SERIE,
            tipo_emissao=tipo,
            modelo=modelo,
        )
    assert erro.value.codigo.value == "EMITENTE_CPF_NAO_SUPORTADO"
    if tipo != "4":
        assert "2, 3 e 5" in str(erro.value.extras["fonte"])


async def test_off_line_9_vale_so_na_nfce(sessao_db, tenant_id):
    """Na NFC-e o 9 passa da regra de tpEmis e para no cadastro (tenant sem a série)."""
    from app.core.catalogo_erros import ErroDeCliente
    from app.nfe.identidade import exigir_emitente_pf

    with pytest.raises(ErroDeCliente) as erro:
        await exigir_emitente_pf(
            sessao_db, tenant_id, cpf=CPF, uf="GO", ie=IE, serie=SERIE, tipo_emissao="9", modelo=65
        )
    assert erro.value.codigo.value == "EMITENTE_CPF_NAO_CADASTRADO"


# ------------------------------------------------------------------ CPF nunca volta no 422


def _variantes_com_cpf(base: dict, caminho: tuple[str, ...]) -> list[dict]:
    """CPF como número JSON, com o nome do campo errado (`CPF`) e um terceiro CPF num campo extra."""
    variantes = []
    for troca in (
        lambda d: d.update(cpf=int(CPF)),
        lambda d: (d.pop("cpf", None), d.update(CPF=CPF)),
        lambda d: d.update(documento_extra=CPF_GEMEO),
    ):
        corpo = copy.deepcopy(base)
        alvo = corpo
        for parte in caminho:
            alvo = alvo[parte]
        troca(alvo)
        variantes.append(corpo)
    return variantes


@pytest.mark.parametrize("indice", [0, 1, 2])
async def test_422_nao_devolve_nem_loga_o_cpf(cliente, produtor, caplog, indice):
    _logs_como_no_boot(caplog)
    cab = produtor["cabecalho"]
    chamadas = [
        (
            "put",
            f"{ROTA_CADASTRO}/{SERIE}",
            _variantes_com_cpf({"cpf": CPF, "uf": "GO", "ie": IE}, ())[indice],
            cab,
        ),
        ("post", "/v1/nfe/gerar", _variantes_com_cpf(_v1(), ("emitente",))[indice], cab),
        ("post", "/v1/nfce/gerar", _variantes_com_cpf(_v1(**NFCE), ("emitente",))[indice], cab),
        (
            "post",
            "/v1/nfe/emitir",
            _variantes_com_cpf(_v1(), ("emitente",))[indice],
            {**cab, "Idempotency-Key": f"pf-422-{indice:04d}"},
        ),
    ]
    for modelo in ("nfe", "nfce"):
        extra = (
            {"nfce": {k: v for k, v in NFCE.items() if k != "modelo"}} if modelo == "nfce" else {}
        )
        corpo = _variantes_com_cpf(
            pedido(emitente=_emitente(), serie=SERIE, **extra), ("emitente",)
        )[indice]
        chamadas.append(("post", f"/v2/{modelo}/documentos", corpo, cabecalho(cab, corpo)))
    for metodo, rota, corpo, cabecalhos in chamadas:
        resposta = await getattr(cliente, metodo)(rota, json=corpo, headers=cabecalhos)
        if indice < 2:
            assert resposta.status_code == 422, (rota, resposta.text)
            _sem_cpf(resposta.text, CPF)
        else:
            # Campo extra: o contrato estrito recusa (422) e o v1 ignora o campo; nos dois, o valor não volta.
            assert resposta.status_code in (201, 422), (rota, resposta.text)
            _sem_cpf(resposta.text, CPF_GEMEO)
    _sem_cpf(caplog.text, CPF, CPF_GEMEO)


class TestCadastroSobSerieNumerada:
    async def test_criar_vinculo_em_serie_ja_numerada_e_recusado(
        self, cliente, tenant_pronto, sessao_db
    ):
        """Dado antigo: a série tem número reservado e nenhum cadastro. Criar o vínculo daria a sequência a um CPF."""
        await _reservar_sem_documento(sessao_db, tenant_pronto["tenant"]["id"], 65)
        criado = await _cadastrar(cliente, tenant_pronto["cabecalho"])
        assert criado.status_code == 409, criado.text
        assert criado.json()["codigo"] == "SERIE_DO_PRODUTOR_EM_USO"
        assert "cadastro recusada" in criado.json()["detail"]
        assert await _vinculo(sessao_db, tenant_pronto["tenant"]["id"]) is None

    async def test_delete_e_put_simultaneos_na_mesma_serie(self, cliente, tenant_pronto, sessao_db):
        """O DELETE lê o registro depois das travas: com um PUT (troca) e dois DELETE ao mesmo tempo, o estado final
        é um dos dois serializados, sem 500 e sem vínculo pela metade."""
        cab = tenant_pronto["cabecalho"]
        await _cadastrar(cliente, cab)
        respostas = await asyncio.gather(
            cliente.delete(f"{ROTA_CADASTRO}/{SERIE}", headers=cab),
            _cadastrar(cliente, cab, cpf=OUTRO_CPF),
            cliente.delete(f"{ROTA_CADASTRO}/{SERIE}", headers=cab),
        )
        assert {r.status_code for r in respostas} <= {200, 204}, [r.text for r in respostas]
        final = await _vinculo(sessao_db, tenant_pronto["tenant"]["id"])
        assert final in (None, (OUTRO_CPF, "GO", IE))

    async def test_delete_espera_a_reserva_em_andamento_e_recusa(
        self, cliente, produtor, sessao_db
    ):
        """Determinístico: a emissão (outra conexão) reservou e ainda não fez commit; o DELETE espera e recebe 409."""
        from app.db.session import obter_sessionmaker
        from app.nfe.identidade import exigir_emitente_pf

        tenant = uuid.UUID(produtor["tenant"]["id"])
        async with obter_sessionmaker()() as emissao:
            await exigir_emitente_pf(
                emissao, tenant, cpf=CPF, uf="GO", ie=IE, serie=SERIE, tipo_emissao="1", modelo=55
            )
            await numeracao.reservar(
                emissao, tenant, emitente=CPF_NA_CHAVE, ambiente="2", serie=SERIE, modelo=55
            )
            apagar = asyncio.create_task(
                cliente.delete(f"{ROTA_CADASTRO}/{SERIE}", headers=produtor["cabecalho"])
            )
            await asyncio.wait({apagar}, timeout=1.0)
            assert not apagar.done(), "o DELETE não esperou a trava da numeração"
            await emissao.commit()
        resposta = await apagar
        assert resposta.status_code == 409, resposta.text
        assert await _vinculo(sessao_db, produtor["tenant"]["id"]) == (CPF, "GO", IE)


async def test_delete_le_o_registro_so_depois_da_trava(cliente, tenant_pronto, sessao_db):
    """Outra transação (um DELETE em andamento) segura as travas da série e já apagou a linha, sem commit. O DELETE
    concorrente espera e, depois, lê a série vazia: 204, sem apagar de novo uma linha que não existe mais."""
    from app.core.idempotencia import travar
    from app.db.session import obter_sessionmaker
    from app.nfe.numeracao import travar_serie_de_cpf
    from sqlalchemy import delete

    cab = tenant_pronto["cabecalho"]
    await _cadastrar(cliente, cab)
    tenant = uuid.UUID(tenant_pronto["tenant"]["id"])
    async with obter_sessionmaker()() as outra:
        await travar(outra, tenant, f"produtor_rural:{SERIE}")
        await travar_serie_de_cpf(outra, tenant, SERIE)
        await outra.execute(
            delete(ProdutorRural).where(
                ProdutorRural.tenant_id == tenant, ProdutorRural.serie == SERIE
            )
        )
        apagar = asyncio.create_task(cliente.delete(f"{ROTA_CADASTRO}/{SERIE}", headers=cab))
        await asyncio.wait({apagar}, timeout=1.0)
        assert not apagar.done(), "o DELETE leu antes da trava"
        await outra.commit()
    resposta = await apagar
    assert resposta.status_code == 204, resposta.text
    # Leu a série já vazia: não "apagou" de novo nem registrou exclusão na trilha.
    sessao_db.expire_all()
    apagados = await sessao_db.scalar(
        select(func.count())
        .select_from(AuditoriaEvento)
        .where(AuditoriaEvento.acao == "produtor_rural.apagar")
    )
    assert apagados == 0
