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

import copy
import logging
import uuid

import pytest
from app.certificates.titular import OID_DADOS_PF
from app.core.logging import BIBLIOTECAS_QUE_VAZAM_DADO
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.invoice import FiscalDocument
from app.db.models.produtor_rural import ProdutorRural
from app.nfe.identidade import Identidade, da_chave
from app.nfe.transporte import ErroTransporte
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import BestAvailableEncryption, pkcs12
from lxml import etree
from sqlalchemy import func, select

from tests.contrato_v2_comum import cabecalho, pedido
from tests.icp_sintetica import PADRAO, campo_pf
from tests.nfe_comum import autorizar_enviado, retorno_evento, tenant_com_escopo
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_nfe_emissao_servico import PEDIDO
from tests.test_nfe_rotas_v1_leiaute import _endpoint_nfce

NS = "http://www.portalfiscal.inf.br/nfe"
CPF = "52998224725"
OUTRO_CPF = "11144477735"
#: CPF cujo "000" + CPF é também um CNPJ válido: as mesmas 14 posições na chave.
CPF_GEMEO = "47251420503"
CNPJ_GEMEO = "000" + CPF_GEMEO
IE = "1234567890"
SERIE = 920
ROTA_CADASTRO = "/v1/me/produtores-rurais"


def pfx_e_cpf(cpf: str = CPF) -> bytes:
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    certificado = PADRAO.titular(chave, cnpj=None, san_valor=campo_pf(cpf), san_oid=OID_DADOS_PF)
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
    "url_qrcode": "https://nfce.example.invalid/qrcode",
    "url_consulta": "https://nfce.example.invalid/consulta",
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

    async def test_regravar_a_serie_troca_o_emitente(self, cliente, tenant_pronto, sessao_db):
        cab = tenant_pronto["cabecalho"]
        await _cadastrar(cliente, cab)
        trocado = await _cadastrar(cliente, cab, cpf=OUTRO_CPF, ie="987654321")
        assert trocado.json()["cpf_mascarado"] == "***.444.777-**"
        sessao_db.expire_all()
        assert await sessao_db.scalar(select(func.count()).select_from(ProdutorRural)) == 1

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
