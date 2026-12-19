"""infRespTec e CSRT por UF em cofre (V7 §10.10, NT 2018.005 v1.52).

Prova, pela rota real e PostgreSQL real, sem SEFAZ (SEFAZ simulada em processo):

1. `hashCSRT` = base64(SHA-1(CSRT + chave)), conferido contra o exemplo do §2.4 da NT oficial (fonte com sha256);
2. com os dados configurados, o grupo vai na NF-e e na NFC-e (v2 e `/v1/nfe/gerar`), na posição do XSD e com o
   hash da chave da própria nota; sem os dados, não vai;
3. o CSRT fica no cofre (AAD = tenant + UF + idCSRT) e nunca volta: nem em resposta, nem em erro, log, auditoria
   ou XML; no máximo 5 por UF, inclusive com gravações simultâneas;
4. só a chave do dono do tenant configura (a credencial de vínculo recebe 403).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import uuid
from pathlib import Path

import pytest
import yaml
from app.api.v1 import responsavel_tecnico as rotas_rt
from app.core.crypto import ErroDeCriptografia
from app.core.resiliencia import registro_padrao
from app.core.vault import obter_cofre
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.responsavel_tecnico import CsrtTenant
from app.nfe import leiaute
from app.nfe.responsavel_tecnico import ResponsavelTecnico, hash_csrt
from app.nfe.responsavel_tecnico_servico import aad
from app.nfe.validacao import validar_xsd
from lxml import etree
from sqlalchemy import select

from tests.consumidor_comum import criar_consumidor, criar_tenant, ligar_admin, vincular
from tests.contrato_v2_comum import cabecalho, pedido, pedido_nfce
from tests.test_integracao_nfe_nfce import PEDIDO_NFE

RAIZ = Path(__file__).resolve().parent.parent
NS = "{http://www.portalfiscal.inf.br/nfe}"
NT = "sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/NT-2018.005-v.1.52.pdf"
#: Exemplo do §2.4 da NT 2018.005 v1.52 (valores fictícios publicados na própria NT).
CHAVE_NT = "41180678393592000146558900000006041028190697"
CSRT_NT = "G8063VRTNDMO886SFNK5LDUDEI24XJ22YIPO"
HASH_NT = "aWv6LeEM4X6u4+qBI2OYZ8grigw="

#: CSRT sintético deste teste: 36 alfanuméricos que não existem em lugar nenhum fora daqui.
CSRT = "TESTECSRT" + uuid.uuid4().hex[:27].upper()
DADOS = {
    "cnpj": "11222333000181",
    "contato": "Contato Teste",
    "email": "contato@exemplo.invalid",
    "fone": "62999990000",
}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.obter("simulador:autorizacao").resetar()


async def _configurar(cliente, cab: dict, *, csrt: str | None = CSRT, uf: str = "GO") -> None:
    resposta = await cliente.put("/v1/me/responsavel-tecnico", json=DADOS, headers=cab)
    assert resposta.status_code == 200, resposta.text
    if csrt is not None:
        gravado = await cliente.put(
            "/v1/me/responsavel-tecnico/csrt",
            json={"uf": uf, "id_csrt": "01", "csrt": csrt},
            headers=cab,
        )
        assert gravado.status_code == 200, gravado.text


async def _csrt(cliente, cab: dict, uf: str, id_csrt: str, csrt: str = CSRT):
    return await cliente.put(
        "/v1/me/responsavel-tecnico/csrt",
        json={"uf": uf, "id_csrt": id_csrt, "csrt": csrt},
        headers=cab,
    )


async def _xml_emitido(cliente, cab: dict, corpo: dict, modelo: str = "nfe") -> etree._Element:
    emitido = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(cab, corpo)
    )
    assert emitido.status_code == 201, emitido.text
    xml = await cliente.get(f"/v2/{modelo}/documentos/{corpo['referencia']}/xml", headers=cab)
    assert xml.status_code == 200
    assert CSRT.encode() not in xml.content, "o CSRT não pode ir para o XML"
    return etree.fromstring(xml.content)


# ------------------------------------------------------------------------------- NT 2018.005


class TestHashDaNota:
    def test_fonte_oficial_e_a_registrada_no_manifesto(self) -> None:
        manifesto = yaml.safe_load((RAIZ / "sources" / "manifest.yaml").read_text(encoding="utf-8"))
        [fonte] = [f for f in manifesto["fontes"] if f.get("arquivo") == NT]
        assert fonte["url_arquivo"].startswith("https://www.nfe.fazenda.gov.br/portal/")
        assert hashlib.sha256((RAIZ / NT).read_bytes()).hexdigest() == fonte["sha256"]

    def test_exemplo_do_paragrafo_2_4(self) -> None:
        assert hash_csrt(CSRT_NT, CHAVE_NT) == HASH_NT
        assert len(HASH_NT) == 28

    @pytest.mark.parametrize(
        ("valor", "aceito"),
        [
            (HASH_NT, True),
            (base64.b64encode(b"x" * 19).decode(), False),
            (base64.b64encode(b"x" * 21).decode(), False),
            ("não é base64!!!!!!!!!!!!!!!", False),
            ("@" * 28, False),
        ],
    )
    def test_hash_csrt_conta_octetos_como_o_xsd(self, valor: str, aceito: bool) -> None:
        """`hashCSRT` é `base64Binary` com `length 20`: 20 bytes, não 20 caracteres (o exemplo da NT tem 28)."""
        grupo = {"CNPJ": "11222333000181", "xContato": "Contato", "email": "a@b.invalid"}
        dados = {**grupo, "fone": "62999990000", "idCSRT": "01", "hashCSRT": valor}
        divergencias = leiaute.conferir(leiaute.elemento("infRespTec"), dados)
        assert (not divergencias) is aceito, divergencias

    def test_grupo_sem_csrt_so_tem_contato_e_repr_nao_mostra_o_csrt(self) -> None:
        sem = ResponsavelTecnico("11222333000181", "Contato", "a@b.invalid", "62999990000")
        assert set(sem.grupo(CHAVE_NT)) == {"CNPJ", "xContato", "email", "fone"}
        com = ResponsavelTecnico(
            "11222333000181", "Contato", "a@b.invalid", "62999990000", id_csrt="01", csrt=CSRT_NT
        )
        assert com.grupo(CHAVE_NT)["hashCSRT"] == HASH_NT
        assert CSRT_NT not in repr(com)


# ------------------------------------------------------------------------------- grupo no documento


class TestGrupoNoDocumento:
    async def test_nfe_v2_leva_o_grupo_com_o_hash_da_propria_chave(
        self, cliente, tenant_pronto
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _configurar(cliente, cab)
        raiz = await _xml_emitido(cliente, cab, pedido())
        inf = raiz.find(f".//{NS}infNFe")
        grupo = inf.find(f"{NS}infRespTec")
        chave = inf.attrib["Id"][3:]
        assert [filho.tag.removeprefix(NS) for filho in grupo] == [
            "CNPJ",
            "xContato",
            "email",
            "fone",
            "idCSRT",
            "hashCSRT",
        ]
        assert grupo.findtext(f"{NS}CNPJ") == DADOS["cnpj"]
        assert grupo.findtext(f"{NS}idCSRT") == "01"
        assert grupo.findtext(f"{NS}hashCSRT") == hash_csrt(CSRT, chave)
        # Ordem do XSD: depois de infAdic/pag, antes do fim de infNFe. Uma vez só: o caminho do conteúdo pronto
        # (v2) volta antes do caminho do v1 no gerador, e o XML passou no XSD oficial na emissão.
        assert inf[-1] is grupo and len(inf.findall(f"{NS}infRespTec")) == 1

    async def test_nfce_v2_tambem_leva_o_grupo(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]
        await _configurar(cliente, cab)
        raiz = await _xml_emitido(cliente, cab, pedido_nfce(), modelo="nfce")
        chave = raiz.find(f".//{NS}infNFe").attrib["Id"][3:]
        assert chave[20:22] == "65"
        assert raiz.findtext(f".//{NS}infRespTec/{NS}hashCSRT") == hash_csrt(CSRT, chave)

    async def test_sem_csrt_da_uf_o_grupo_vai_sem_hash(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]
        await _configurar(cliente, cab, uf="PR")
        grupo = (await _xml_emitido(cliente, cab, pedido())).find(f".//{NS}infRespTec")
        assert grupo is not None and grupo.find(f"{NS}hashCSRT") is None

    async def test_sem_dados_configurados_o_grupo_nao_sai(self, cliente, tenant_pronto) -> None:
        raiz = await _xml_emitido(cliente, tenant_pronto["cabecalho"], pedido())
        assert raiz.find(f".//{NS}infRespTec") is None

    async def test_nfe_v1_gerada_leva_o_grupo_depois_de_infadic(
        self, cliente, tenant_pronto
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _configurar(cliente, cab)
        corpo = {**PEDIDO_NFE, "informacoes_adicionais": "Pedido 1"}
        resposta = await cliente.post("/v1/nfe/gerar", json=corpo, headers=cab)
        assert resposta.status_code == 201, resposta.text
        assert CSRT not in resposta.text
        inf = etree.fromstring(resposta.json()["xml"].encode()).find(f".//{NS}infNFe")
        nomes = [filho.tag.removeprefix(NS) for filho in inf]
        assert nomes[-2:] == ["infAdic", "infRespTec"] and nomes.count("infRespTec") == 1
        validar_xsd(resposta.json()["xml"].encode())
        chave = resposta.json()["chave"]
        assert inf.findtext(f"{NS}infRespTec/{NS}hashCSRT") == hash_csrt(CSRT, chave)

    @pytest.mark.parametrize("tipo_emissao", ["1", "9"])
    async def test_nfce_v1_gerada_on_line_e_off_line_leva_o_grupo(
        self, cliente, tenant_pronto, tipo_emissao
    ) -> None:
        """V7 §10.10: o grupo vai também na NFC-e gerada pela v1 e na off-line (o XML que é transmitido depois)."""
        from tests.test_nfce_emitir_rota import _pedido_nfce

        cab = tenant_pronto["cabecalho"]
        await _configurar(cliente, cab)
        extra = (
            {
                "tipo_emissao": "9",
                "contingencia": {
                    "dh_cont": "2026-12-15T10:00:00-03:00",
                    "justificativa": "Sem comunicacao com a SEFAZ autorizadora",
                },
            }
            if tipo_emissao == "9"
            else {}
        )
        resposta = await cliente.post("/v1/nfce/gerar", json=_pedido_nfce(**extra), headers=cab)
        assert resposta.status_code == 201, resposta.text
        assert CSRT not in resposta.text
        xml = resposta.json()["xml"].encode()
        validar_xsd(xml)
        chave = resposta.json()["chave"]
        assert chave[34] == tipo_emissao
        assert etree.fromstring(xml).findtext(f".//{NS}infRespTec/{NS}hashCSRT") == hash_csrt(
            CSRT, chave
        )

    async def test_o_ultimo_csrt_gravado_e_o_que_assina(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]
        await _configurar(cliente, cab)
        segundo = "OUTROCSRT" + "9" * 20
        assert (await _csrt(cliente, cab, "GO", "02", segundo)).json()["em_uso"] is True
        raiz = await _xml_emitido(cliente, cab, pedido())
        chave = raiz.find(f".//{NS}infNFe").attrib["Id"][3:]
        assert raiz.findtext(f".//{NS}idCSRT") == "02"
        assert raiz.findtext(f".//{NS}hashCSRT") == hash_csrt(segundo, chave)
        lido = (await cliente.get("/v1/me/responsavel-tecnico", headers=cab)).json()
        assert {(c["id_csrt"], c["em_uso"]) for c in lido["csrt"]} == {("01", False), ("02", True)}


# ------------------------------------------------------------------------------- configuração e sigilo


class TestConfiguracao:
    async def test_dados_fora_do_leiaute_sao_recusados_campo_a_campo(
        self, cliente, tenant_pronto
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        errado = {"cnpj": "11222333000180", "contato": "X", "email": "a@b", "fone": "62-9999"}
        resposta = await cliente.put("/v1/me/responsavel-tecnico", json=errado, headers=cab)
        assert resposta.status_code == 422
        campos = {d["campo"] for d in resposta.json()["detalhes"]}
        assert {"cnpj", "xContato", "email", "fone"} <= {c.rsplit("/", 1)[-1] for c in campos}
        lido = (await cliente.get("/v1/me/responsavel-tecnico", headers=cab)).json()
        assert lido == {
            "configurado": False,
            "cnpj": None,
            "contato": None,
            "email": None,
            "fone": None,
            "csrt": [],
        }

    async def test_regravar_troca_os_dados(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]
        await _configurar(cliente, cab, csrt=None)
        novo = {**DADOS, "contato": "Outro Contato"}
        assert (await cliente.put("/v1/me/responsavel-tecnico", json=novo, headers=cab)).json()[
            "contato"
        ] == "Outro Contato"

    @pytest.mark.parametrize(
        ("corpo", "campo"),
        [
            ({"uf": "GO", "id_csrt": "1", "csrt": CSRT}, "id_csrt"),
            ({"uf": "GO", "id_csrt": "01", "csrt": CSRT[:15]}, "csrt"),
            ({"uf": "GO", "id_csrt": "01", "csrt": CSRT[:-1] + "-"}, "csrt"),
        ],
    )
    async def test_csrt_fora_do_formato_nao_ecoa_o_valor(
        self, cliente, tenant_pronto, corpo, campo
    ) -> None:
        resposta = await cliente.put(
            "/v1/me/responsavel-tecnico/csrt", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422
        assert campo in {d["campo"] for d in resposta.json()["detalhes"]}
        assert CSRT[:15] not in resposta.text

    async def test_uf_desconhecida_e_recusada(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]
        assert (await _csrt(cliente, cab, "XX", "01")).status_code == 422
        apagar = await cliente.delete("/v1/me/responsavel-tecnico/csrt/XX/01", headers=cab)
        assert apagar.status_code == 422

    async def test_csrt_nunca_volta_e_fica_selado_por_uf(
        self, cliente, tenant_pronto, sessao_db, caplog
    ) -> None:
        caplog.set_level(logging.DEBUG)
        cab = tenant_pronto["cabecalho"]
        await cliente.put("/v1/me/responsavel-tecnico", json=DADOS, headers=cab)
        gravado = await _csrt(cliente, cab, "go", "01")
        assert gravado.status_code == 200
        assert gravado.json()["uf"] == "GO" and gravado.json()["em_uso"] is True
        lido = await cliente.get("/v1/me/responsavel-tecnico", headers=cab)
        await _xml_emitido(cliente, cab, pedido())
        for texto in (gravado.text, lido.text, caplog.text):
            assert CSRT not in texto

        sessao_db.expire_all()
        linha = await sessao_db.scalar(select(CsrtTenant))
        assert CSRT.encode() not in linha.csrt_selado and CSRT not in repr(linha)
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        cofre = obter_cofre()
        assert cofre.abrir(linha.csrt_selado, aad=aad(tenant_id, "GO", "01")) == CSRT.encode()
        with pytest.raises(ErroDeCriptografia):
            cofre.abrir(linha.csrt_selado, aad=aad(tenant_id, "PR", "01"))
        with pytest.raises(ErroDeCriptografia):
            cofre.abrir(linha.csrt_selado, aad=aad(tenant_id, "GO", "02"))

        trilha = (await sessao_db.scalars(select(AuditoriaEvento))).all()
        assert any(e.acao == "responsavel_tecnico.csrt.gravar" for e in trilha)
        assert all(CSRT not in repr(e.detalhe) + (e.recurso_id or "") for e in trilha)

    async def test_no_maximo_cinco_por_uf_e_apagar_libera(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]
        for indice in range(1, 6):
            assert (await _csrt(cliente, cab, "PR", f"0{indice}")).status_code == 200
        sexto = await _csrt(cliente, cab, "PR", "06")
        assert sexto.status_code == 409 and sexto.json()["codigo"] == "CSRT_LIMITE_DA_UF"
        assert (await _csrt(cliente, cab, "PR", "03")).status_code == 200, "regravar não conta"
        assert (await _csrt(cliente, cab, "SC", "01")).status_code == 200, "o limite é por UF"
        apagar = await cliente.delete("/v1/me/responsavel-tecnico/csrt/pr/02", headers=cab)
        assert apagar.status_code == 204
        de_novo = await cliente.delete("/v1/me/responsavel-tecnico/csrt/PR/02", headers=cab)
        assert de_novo.status_code == 204, "apagar é idempotente"
        assert (await _csrt(cliente, cab, "PR", "06")).status_code == 200

    async def test_apagar_tira_so_o_csrt_pedido(self, cliente, tenant_pronto, sessao_db) -> None:
        """Apagar o `idCSRT` errado deixaria valendo o revogado e levaria o bom."""
        cab = tenant_pronto["cabecalho"]
        for uf, indice in (("PR", "01"), ("PR", "02"), ("SC", "02")):
            await _csrt(cliente, cab, uf, indice)
        await cliente.delete("/v1/me/responsavel-tecnico/csrt/PR/02", headers=cab)
        restantes = (await sessao_db.execute(select(CsrtTenant.uf, CsrtTenant.id_csrt))).all()
        assert sorted(map(tuple, restantes)) == [("PR", "01"), ("SC", "02")]

    async def test_gravacoes_simultaneas_nao_passam_do_limite(
        self, cliente, tenant_pronto, sessao_db, monkeypatch
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        for indice in range(1, 5):
            await _csrt(cliente, cab, "PR", f"0{indice}")
        # Pausa entre contar e gravar: sem a trava por UF, as quatro contariam 4 e gravariam juntas.
        original = rotas_rt.auditoria.registrar

        async def devagar(*args, **kwargs):
            await asyncio.sleep(0.3)
            return await original(*args, **kwargs)

        monkeypatch.setattr(rotas_rt.auditoria, "registrar", devagar)
        respostas = await asyncio.gather(*(_csrt(cliente, cab, "PR", f"1{n}") for n in range(4)))
        assert sorted(r.status_code for r in respostas) == [200, 409, 409, 409]
        sessao_db.expire_all()
        total = (await sessao_db.scalars(select(CsrtTenant).where(CsrtTenant.uf == "PR"))).all()
        assert len(total) == 5

    async def test_gravacoes_simultaneas_respondem_em_uso_pela_mesma_regra_da_emissao(
        self, cliente, tenant_pronto, monkeypatch
    ) -> None:
        """A gravação que esperou a trava é a última: é ela que fica em uso, e a resposta de cada PUT diz a
        verdade pela mesma regra da leitura e da emissão."""
        cab = tenant_pronto["cabecalho"]
        original = rotas_rt.travar
        chamadas: list[str] = []

        async def travar_atrasado(db, tenant_id, chave):
            chamadas.append(chave)
            if len(chamadas) == 1:
                await asyncio.sleep(0.5)
            return await original(db, tenant_id, chave)

        monkeypatch.setattr(rotas_rt, "travar", travar_atrasado)
        primeira = asyncio.create_task(_csrt(cliente, cab, "GO", "01"))
        await asyncio.sleep(0.1)
        segunda = await _csrt(cliente, cab, "GO", "02")
        primeira_resposta = await primeira
        assert segunda.json()["em_uso"] is True and primeira_resposta.json()["em_uso"] is True
        assert primeira_resposta.json()["atualizado_em"] > segunda.json()["atualizado_em"]
        lido = (await cliente.get("/v1/me/responsavel-tecnico", headers=cab)).json()
        assert [c["id_csrt"] for c in lido["csrt"] if c["em_uso"]] == ["01"]


class TestSoDoDono:
    async def test_vinculado_nao_le_nem_grava_csrt(self, cliente, app_teste) -> None:
        ligar_admin(app_teste)
        dono = await criar_consumidor(cliente)
        outro = await criar_consumidor(cliente)
        tenant = await criar_tenant(cliente, dono, escopos=["leitura", "emissao"])
        vinculo = await vincular(cliente, tenant, outro, ["leitura", "emissao"])
        for resposta in (
            await cliente.put("/v1/me/responsavel-tecnico", json=DADOS, headers=vinculo["cab"]),
            await _csrt(cliente, vinculo["cab"], "GO", "01"),
            await cliente.get("/v1/me/responsavel-tecnico", headers=vinculo["cab"]),
            await cliente.delete("/v1/me/responsavel-tecnico/csrt/GO/01", headers=vinculo["cab"]),
        ):
            assert resposta.status_code == 403, resposta.text
        assert (await _csrt(cliente, tenant["cab"], "GO", "01")).status_code == 200
