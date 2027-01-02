"""Texto que o XML 1.0 não aceita é 422 na entrada da API, com o campo e sem o valor, e nada fica gravado.

Sem a dependência `exigir_texto_limpo`, cada emissão de `EMISSOES` respondia 500 (o `lxml` levanta `ValueError` no meio da
geração) ou, no CT-e e no MDF-e, um 422 com o texto da exceção; o NUL em parâmetro de consulta ou em campo de formulário
derrubava a instrução no PostgreSQL. Rotas reais, PostgreSQL real, transporte espião.
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from typing import Any

import pytest
from app.batches.csv import ler_csv
from app.core.modelos_producao import MODELOS_HABILITAVEIS
from app.core.texto_limpo import (
    PROFUNDIDADE_MAXIMA,
    ProfundidadeExcedida,
    campo_invalido,
    texto_invalido,
)
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, update

from tests import bpe_comum, test_producao_trava
from tests.test_emissoes_ramos import pronto as pronto_nfse
from tests.test_lotes import csv_de
from tests.test_producao_trava import PEDIDOS, _contar

__all__ = ["pronto_nfse"]

tenant_de_producao = test_producao_trava.tenant_de_producao

RUIM = "Texto\x08 livre"
#: Um de cada classe que a produção `Char` deixa de fora.
INVALIDOS = ["\x00", "\x08", "\x0b", "\x1f", "\ufffe", "\uffff", "\ud800", "\udfff"]
VALIDOS = ["", "\t\n\r", "\x7f\x85", "ação — ok", "\ud7ff\ue000\ufffd", "\U00010000\U0010ffff"]


def _homologacao(rota: str) -> tuple[str, dict[str, Any]]:
    _, caminho, corpo = PEDIDOS[rota]
    return caminho, {**corpo, "ambiente": "2"}


#: Documento → (rota, corpo válido, caminho de um campo de texto livre que vai ao XML).
EMISSOES: dict[str, tuple[tuple[str, dict[str, Any]], tuple[str | int, ...]]] = {
    "nfe": (_homologacao("nfe_emissao.emitir_nfe"), ("emitente", "nome")),
    "nfce": (_homologacao("nfce.emitir_nfce"), ("emitente", "nome")),
    "cte": (PEDIDOS["transportes_transmissao.emitir_cte"][1:], ("natureza_operacao",)),
    "mdfe": (PEDIDOS["transportes_transmissao.emitir_mdfe"][1:], ("emitente", "nome")),
    "nf3e": (PEDIDOS["nf3e.emitir_nf3e"][1:], ("emit", "xNome")),
    "nfcom": (PEDIDOS["nfcom.emitir_nfcom"][1:], ("emitente", "xNome")),
    "nfag": (PEDIDOS["nfag.emitir_nfag"][1:], ("emitente", "xNome")),
    "nfgas": (PEDIDOS["nfgas.emitir_nfgas"][1:], ("emitente", "xNome")),
    "bpe": (
        (
            "/v1/bpe/emitir",
            {
                "serie": 1,
                "dhEmi": bpe_comum.MOMENTO.isoformat(),
                "emitente": bpe_comum.emitente(),
                "documento": bpe_comum.documento(),
            },
        ),
        ("emitente", "xNome"),
    ),
    "dce": (PEDIDOS["dce.emitir_dce"][1:], ("documento", "emit", "xNome")),
}


def _com(corpo: dict[str, Any], caminho: tuple[str | int, ...], valor: str) -> dict[str, Any]:
    novo = copy.deepcopy(corpo)
    alvo: Any = novo
    for parte in caminho[:-1]:
        alvo = alvo[parte]
    assert isinstance(alvo[caminho[-1]], str)
    alvo[caminho[-1]] = valor
    return novo


async def _gravado(sessao) -> tuple[int, ...]:
    numeros = [
        await sessao.scalar(select(func.count()).select_from(tabela))
        for tabela in (NumeracaoIdentidade,)
    ]
    return (*await _contar(sessao), *numeros)


@pytest.fixture
async def emissor(app_teste, sessao_db, tenant_de_producao):
    """Tudo habilitado e com endereço: o que impede a emissão é só o texto. O 500 chega como resposta."""
    await sessao_db.execute(update(Tenant).values(producao_modelos=list(MODELOS_HABILITAVEIS)))
    sessao_db.add_all(
        WebserviceSefaz(
            uf=uf,
            ambiente=ambiente,
            modelo=modelo,
            servico=servico,
            url="https://autorizador.invalida/ws",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://autorizador.invalida",
        )
        for modelo in ("55", "65", "57", "58", "62", "63", "66", "75", "76")
        for uf in ("GO", "RS")
        for servico in ServicoSefaz
        for ambiente in "12"
    )
    await sessao_db.commit()
    transporte = ASGITransport(app=app_teste, raise_app_exceptions=False)
    async with AsyncClient(
        transport=transporte, base_url="http://teste", headers=tenant_de_producao["cabecalho"]
    ) as cliente:
        yield {**tenant_de_producao, "cliente": cliente}


def _recusado(resposta, campo: str, *, sem: str = RUIM) -> None:
    assert resposta.status_code == 422, resposta.text
    corpo = resposta.json()
    assert corpo["codigo"] == "PEDIDO_INVALIDO", resposta.text
    assert [d["campo"] for d in corpo["detalhes"]] == [campo], resposta.text
    assert sem not in resposta.text and json.dumps(sem)[1:-1] not in resposta.text


class TestConferencia:
    @pytest.mark.parametrize("ruim", INVALIDOS, ids=lambda c: f"U+{ord(c):04X}")
    def test_invalido_em_qualquer_posicao(self, ruim: str) -> None:
        assert all(texto_invalido(t) for t in (ruim, f"a{ruim}", f"{ruim}a", f"a{ruim}b"))

    @pytest.mark.parametrize("texto", VALIDOS, ids=range(len(VALIDOS)))
    def test_valido(self, texto: str) -> None:
        assert not texto_invalido(texto)

    @pytest.mark.parametrize(
        ("valor", "campo"),
        [
            ("\x00", "corpo"),
            ({"a": 1, "b": None, "c": True, "d": 1.5, "e": "ok"}, None),
            ({"a": [{"b": "ok"}, {"b": "x\x01"}]}, "corpo.a[1].b"),
            ([["ok", ["\x00"]]], "corpo[0][1][0]"),
            ({"a": {"b\x00": 1}}, "corpo.a (nome de campo)"),
            ({"a": "x\x00", "b": "y\x00"}, "corpo.a"),
            (["x\x00", "y\x00"], "corpo[0]"),
            ({"n" * 300: "\x00"}, "corpo." + "n" * 194),
        ],
    )
    def test_caminho_do_primeiro(self, valor: Any, campo: str | None) -> None:
        assert campo_invalido(valor, "corpo") == campo

    def test_quem_procura_o_caminho_concorda_com_a_conferencia_rapida(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        corpo = {"a": ["b", 1, None, {"c": "é\t"}]}
        assert campo_invalido(corpo, "corpo") is None
        monkeypatch.setattr("app.core.texto_limpo._limpo", lambda _valor: False)
        assert campo_invalido(corpo, "corpo") is None

    def test_profundidade_maxima(self) -> None:
        fundo: Any = "\x00"
        for _ in range(PROFUNDIDADE_MAXIMA):
            fundo = [fundo]
        assert campo_invalido(fundo, "corpo") == "corpo" + "[0]" * PROFUNDIDADE_MAXIMA
        with pytest.raises(ProfundidadeExcedida):
            campo_invalido([fundo], "corpo")
        with pytest.raises(ProfundidadeExcedida):
            campo_invalido({"a": fundo}, "corpo")

    @pytest.mark.parametrize("folha", ["ok", 1, None, {}, []])
    def test_profundidade_maxima_do_corpo_limpo(self, folha: Any) -> None:
        niveis = PROFUNDIDADE_MAXIMA - isinstance(folha, dict | list)
        fundo: Any = folha
        for _ in range(niveis):
            fundo = [fundo, {"lado": "ok"}] if fundo is not folha else [fundo]
        assert campo_invalido(fundo, "corpo") is None
        with pytest.raises(ProfundidadeExcedida):
            campo_invalido([fundo], "corpo")


class TestInventario:
    async def test_toda_rota_recusa_antes_de_credencial_e_de_banco(
        self, app_teste, monkeypatch
    ) -> None:
        """Cada operação do app vivo, sem credencial e com o banco fora: a recusa é a do texto, não 401, 404 nem 500."""

        def sem_banco(*_a: object, **_k: object) -> None:
            raise AssertionError("a conferência do texto vem antes do banco")

        monkeypatch.setattr("app.db.session.obter_sessionmaker", sem_banco)
        operacoes = [
            (metodo.upper(), re.sub(r"\{[^}]+\}", "1", caminho))
            for caminho, metodos in app_teste.openapi()["paths"].items()
            for metodo in metodos
        ]
        assert len(operacoes) > 300
        transporte = ASGITransport(app=app_teste, raise_app_exceptions=False)
        async with AsyncClient(transport=transporte, base_url="http://teste") as cliente:
            for metodo, caminho in operacoes:
                resposta = await cliente.request(metodo, f"{caminho}?x=a%00b")
                assert resposta.status_code == 422, (metodo, caminho, resposta.text)
                assert resposta.json()["detalhes"][0]["campo"] == "consulta.x", (metodo, caminho)


class TestEmissao:
    @pytest.mark.parametrize("documento", EMISSOES)
    async def test_recusa_antes_de_numero_certificado_banco_e_rede(
        self, emissor, sessao_db, documento: str
    ) -> None:
        (rota, corpo), campo = EMISSOES[documento]
        antes = await _gravado(sessao_db)
        resposta = await emissor["cliente"].post(
            rota,
            json=_com(corpo, campo, RUIM),
            headers={"Idempotency-Key": f"texto-{uuid.uuid4().hex}"},
        )
        _recusado(resposta, "corpo." + ".".join(map(str, campo)))
        assert await _gravado(sessao_db) == antes
        assert (emissor["espiao"].chamadas, emissor["abertos"]) == ([], [])

    async def test_nfse(self, cliente, pronto_nfse, sessao_db) -> None:
        antes = await _gravado(sessao_db)
        resposta = await cliente.post(
            "/v1/emissoes",
            json={"valor": 10, "descricao": RUIM},
            headers={**pronto_nfse["cabecalho"], "Idempotency-Key": "texto-nfse-0001"},
        )
        _recusado(resposta, "corpo.descricao")
        assert await _gravado(sessao_db) == antes

    async def test_controle_positivo_o_mesmo_pedido_sem_o_caractere_vai_a_rede(
        self, emissor
    ) -> None:
        (rota, corpo), campo = EMISSOES["nfcom"]
        await emissor["cliente"].post(
            rota,
            json=_com(corpo, campo, "Texto livre"),
            headers={"Idempotency-Key": "texto-limpo-0001"},
        )
        assert emissor["espiao"].chamadas

    async def test_corpo_livre_e_nome_de_campo(self, emissor) -> None:
        rota = f"/v2/nfe/documentos/{uuid.uuid4().hex}/eventos"
        base = {"tipo": "cancelamento", "idempotencia": "texto-0001"}
        valor = await emissor["cliente"].post(rota, json={**base, "dados": {"x": RUIM}})
        _recusado(valor, "corpo.dados.x")
        nome = await emissor["cliente"].post(rota, json={**base, "dados": {RUIM: "x"}})
        _recusado(nome, "corpo.dados (nome de campo)")


class TestForaDoCorpoJson:
    async def test_caminho_e_consulta(self, emissor) -> None:
        cliente = emissor["cliente"]
        # O `instance` de todo erro é o caminho pedido; a mensagem e os detalhes dizem só o nome do parâmetro.
        caminho = await cliente.get("/v2/nfe/documentos/abc%00def")
        assert caminho.status_code == 422, caminho.text
        assert caminho.json()["detalhes"][0]["campo"] == "caminho.referencia"
        assert "abc" not in caminho.json()["detail"]
        _recusado(await cliente.get("/v1/lotes?cursor=a%00b"), "consulta.cursor", sem="a\x00b")
        _recusado(await cliente.get("/v1/lotes?a%00b=1"), "consulta (nome de campo)", sem="a\x00b")

    async def test_campo_de_formulario_e_nome_de_arquivo(self, emissor) -> None:
        cliente = emissor["cliente"]
        apelido = await cliente.post(
            "/v1/me/certificados",
            files={"arquivo": ("c.pfx", b"x", "application/x-pkcs12")},
            data={"senha": "senha", "apelido": RUIM},
        )
        _recusado(apelido, "formulario.apelido")
        limite = "limite"
        corpo = (
            f'--{limite}\r\nContent-Disposition: form-data; name="arquivo"; filename="a\x01.csv"\r\n'
            f"Content-Type: text/csv\r\n\r\nx\r\n--{limite}--\r\n"
        )
        nome = await cliente.post(
            "/v1/lotes",
            content=corpo.encode(),
            headers={"Content-Type": f"multipart/form-data; boundary={limite}"},
        )
        _recusado(nome, "formulario.arquivo", sem="a\x01")

    async def test_mcp_responde_pelo_protocolo(self, emissor) -> None:
        """O `/mcp` lê o próprio corpo; as rotas que ele chama por dentro passam pela conferência."""
        resposta = await emissor["cliente"].post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": RUIM}
        )
        assert resposta.status_code == 200 and resposta.json()["error"]["code"] == -32601

    @pytest.mark.parametrize(
        ("conteudo", "tipo"),
        [
            (b"{", "application/json"),
            (b"", "application/json"),
            (b"texto", "application/octet-stream"),
            (b"[" * 200_000, "application/json"),
        ],
        ids=["json-quebrado", "vazio", "outro-tipo", "fundo-demais"],
    )
    async def test_corpo_que_nao_e_json_segue_com_a_rota(
        self, emissor, conteudo: bytes, tipo: str
    ) -> None:
        resposta = await emissor["cliente"].post(
            "/v1/nfe/emitir",
            content=conteudo,
            headers={"Content-Type": tipo, "Idempotency-Key": "texto-nao-json"},
        )
        assert resposta.status_code in (400, 422), resposta.text
        assert "detalhes" not in resposta.json()

    @pytest.mark.parametrize("corpo", [b"{", b"[1, 2"], ids=["quebrado", "sem-fecho"])
    async def test_rota_sem_corpo_ignora_o_corpo_que_nao_se_le(self, emissor, corpo: bytes) -> None:
        resposta = await emissor["cliente"].request(
            "GET", "/health/live", content=corpo, headers={"Content-Type": "application/json"}
        )
        assert resposta.status_code == 200, resposta.text


#: Rotas com corpo JSON, uma de cada regra de redação do 422 (`app/main.py`) e uma sem redação.
ROTAS_DE_CORPO = [
    ("POST", "/v1/nfe/emitir"),
    ("POST", "/v1/bpe/emitir"),
    ("POST", "/v1/dce/emitir"),
    ("POST", "/v1/nfag/emitir"),
    ("POST", "/v1/credenciais-municipais"),
    ("PUT", "/v1/me/responsavel-tecnico/csrt"),
    ("PUT", "/v2/nfce/credenciais/csc"),
    ("PUT", "/v2/transportador/credenciais"),
    ("POST", "/v1/emissoes"),
]
FORA_DO_UTF8 = b"\xff\xfe\x00CPF11144477735"


class TestCorpoIlegivel:
    @pytest.mark.parametrize(("metodo", "rota"), ROTAS_DE_CORPO, ids=[r for _, r in ROTAS_DE_CORPO])
    @pytest.mark.parametrize("tipo", ["application/octet-stream", "text/plain", "application/json"])
    async def test_fora_do_utf8_e_422_sem_ecoar_os_bytes(
        self, emissor, metodo: str, rota: str, tipo: str
    ) -> None:
        resposta = await emissor["cliente"].request(
            metodo,
            rota,
            content=FORA_DO_UTF8,
            headers={"Content-Type": tipo, "Idempotency-Key": "texto-utf8-0001"},
        )
        assert resposta.status_code in (400, 422), resposta.text
        assert "11144477735" not in resposta.text and "\\uff" not in resposta.text.lower()

    @pytest.mark.parametrize(
        ("metodo", "rota", "status"),
        [("POST", "/v1/nfe/emitir", 422), ("POST", "/mcp", 400)],
    )
    async def test_json_fundo_demais_e_recusado_sem_500(
        self, emissor, metodo: str, rota: str, status: int
    ) -> None:
        """Rota com corpo: o limite comum (422); o `/mcp`, que lê o próprio corpo: o erro de JSON do protocolo."""
        for niveis in (PROFUNDIDADE_MAXIMA + 1, 100_000):
            resposta = await emissor["cliente"].request(
                metodo,
                rota,
                content="[" * niveis + "]" * niveis,
                headers={"Content-Type": "application/json", "Idempotency-Key": "texto-fundo-01"},
            )
            assert resposta.status_code in (400, status), (rota, niveis, resposta.text)
            assert resposta.status_code != 500

    async def test_json_fundo_demais_com_outro_tipo_de_conteudo(self, emissor) -> None:
        """Fora de `application/json` o FastAPI não lê o JSON; a conferência lê, e o fundo demais é a mesma recusa."""
        resposta = await emissor["cliente"].post(
            "/v1/nfe/emitir",
            content="[" * 100_000 + "]" * 100_000,
            headers={"Content-Type": "text/plain", "Idempotency-Key": "texto-fundo-03"},
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["detalhes"][0]["campo"] == "corpo"

    async def test_no_limite_da_profundidade_passa_para_a_rota(self, emissor) -> None:
        corpo: Any = {"x": 1}
        for _ in range(PROFUNDIDADE_MAXIMA - 1):
            corpo = [corpo]
        resposta = await emissor["cliente"].post(
            "/v1/nfe/emitir", json=corpo, headers={"Idempotency-Key": "texto-fundo-02"}
        )
        assert resposta.status_code == 422 and "detalhes" not in resposta.json(), resposta.text


def _multipart(tamanho: int) -> bytes:
    return b"--b\r\n" + b"x" * tamanho + b"\r\n--b--\r\n"


class TestRotaSemCorpo:
    async def test_corpo_de_rota_sem_corpo_nao_e_lido(self, emissor, monkeypatch) -> None:
        """Um anônimo não força leitura nem spool em disco mandando upload para rota que não o recebe."""
        from starlette.requests import Request

        lidos: list[str] = []
        for metodo in ("body", "json", "form"):
            original = getattr(Request, metodo)

            def espiao(self, *a: Any, _m: str = metodo, _o: Any = original, **k: Any) -> Any:
                lidos.append(_m)
                return _o(self, *a, **k)

            monkeypatch.setattr(Request, metodo, espiao)
        for tipo, corpo, status in (
            ("application/json", b"[" + b'"\\u0000",' * 1000 + b"1]", 200),
            ("multipart/form-data; boundary=b", _multipart(1_000_000), 200),
            # Acima do teto do corpo (1 MiB): recusado antes da rota, também sem interpretar.
            ("multipart/form-data; boundary=b", _multipart(2_000_000), 413),
        ):
            resposta = await emissor["cliente"].request(
                "GET", "/health/live", content=corpo, headers={"Content-Type": tipo}
            )
            assert resposta.status_code == status, resposta.text
        assert lidos == []


class TestLoteCsv:
    def test_valor_invalido_recusa_a_linha_e_as_outras_seguem(self) -> None:
        lote = ler_csv(csv_de("lote-0001,40.0\x000,Corte,,,", "lote-0002,40.00,Corte,,,"))
        ruim, boa = lote.linhas
        assert (ruim.erro, ruim.valor) == ("caractere que o XML 1.0 não aceita em: valor", None)
        assert boa.valida and boa.valor == 40

    def test_linha_com_caractere_invalido_sai_sem_a_coluna(self) -> None:
        lote = ler_csv(csv_de("lote-000\x001,40.00,Corte\x08,,,", "lote-0002,40.00,Corte,,,"))
        ruim, boa = lote.linhas
        assert ruim.erro == "caractere que o XML 1.0 não aceita em: idempotency_key, descricao"
        assert (ruim.idempotency_key, ruim.descricao, ruim.valor) == ("", "", 40)
        assert boa.valida

    async def test_o_lote_entra_com_a_linha_recusada_no_relatorio(self, emissor) -> None:
        resposta = await emissor["cliente"].post(
            "/v1/lotes?processar_agora=false",
            files={
                "arquivo": ("lote.csv", csv_de("lote-0001,40.00,Cor\x00te,Fulano,,"), "text/csv")
            },
        )
        assert resposta.status_code == 200, resposta.text
        (linha,) = resposta.json()["relatorio"]
        assert linha["status"] == "ignorada" and "descricao" in linha["erro"], linha


class TestCamposQueChegaramComAJuncao:
    """Campos e rotas das regras da reforma, do contrato v2 de transporte e do Integra Contador: a mesma recusa, antes
    da `Idempotency-Key` e de qualquer gravação."""

    @pytest.mark.parametrize(
        ("modelo", "campo"),
        [
            ("cte", ("natureza_operacao",)),
            ("cteos", ("natureza_operacao",)),
            ("mdfe", ("emitente", "nome")),
        ],
    )
    async def test_v2_de_transporte(
        self, emissor, sessao_db, modelo: str, campo: tuple[str, ...]
    ) -> None:
        from app.db.models.contrato_v2 import DocumentoV2

        from tests.contrato_v2_transportes_comum import pedido

        corpo = _com(pedido(modelo), campo, RUIM)
        antes = await _gravado(sessao_db)
        resposta = await emissor["cliente"].post(
            f"/v2/{modelo}/documentos",
            json=corpo,
            headers={"Idempotency-Key": corpo["referencia"]},
        )
        _recusado(resposta, "corpo." + ".".join(campo))
        assert await _gravado(sessao_db) == antes
        assert await sessao_db.scalar(select(func.count()).select_from(DocumentoV2)) == 0

    async def test_cteos_com_ibscbs(self, emissor, sessao_db) -> None:
        from tests.test_cteos_ibscbs import pedido

        corpo = _com(pedido(ambiente="2"), ("ibscbs", "c_class_trib"), "0000\x0001")
        antes = await _gravado(sessao_db)
        resposta = await emissor["cliente"].post(
            "/v1/transportes/cte-os/emitir",
            json=corpo,
            headers={"Idempotency-Key": "texto-cteos-ibscbs"},
        )
        _recusado(resposta, "corpo.ibscbs.c_class_trib", sem="0000\x0001")
        assert await _gravado(sessao_db) == antes

    @pytest.mark.parametrize("campo", ["inscricao_suframa", "cpf"])
    async def test_nfe_v2_campos_novos_do_emitente(self, emissor, sessao_db, campo: str) -> None:
        from tests.contrato_v2_comum import EMITENTE, pedido

        corpo = pedido(emitente={**EMITENTE, campo: "1234\x005678"})
        antes = await _gravado(sessao_db)
        resposta = await emissor["cliente"].post(
            "/v2/nfe/documentos", json=corpo, headers={"Idempotency-Key": corpo["referencia"]}
        )
        _recusado(resposta, f"corpo.emitente.{campo}", sem="1234\x005678")
        assert await _gravado(sessao_db) == antes

    async def test_integra_contador(self, emissor) -> None:
        resposta = await emissor["cliente"].post(
            "/v1/integra-contador/pgdasd/declaracoes/calculo",
            json={"contribuinte": {"numero": "1234\x005678", "tipo": 2}},
        )
        _recusado(resposta, "corpo.contribuinte.numero", sem="1234\x005678")

    @pytest.mark.parametrize(
        ("rota", "campo"),
        [
            ("/v1/tributario/simples/previa", ("anexo",)),
            ("/v1/tributario/simples/previa", ("competencia",)),
            ("/v1/tributario/simples/apuracao", ("estabelecimentos", 0, "identificador")),
            ("/v1/tributario/simples/apuracao", ("estabelecimentos", 0, "municipio")),
            (
                "/v1/tributario/simples/apuracao",
                ("estabelecimentos", 0, "parcelas", 0, "subitem_lc116"),
            ),
            (
                "/v1/tributario/simples/apuracao",
                ("estabelecimentos", 0, "parcelas", 0, "municipio_iss"),
            ),
            (
                "/v1/tributario/simples/apuracao",
                ("estabelecimentos", 0, "parcelas", 0, "qualificacoes", 0, "tributo"),
            ),
            ("/v1/tributario/simples/apuracao", ("historico", 0, "competencia")),
        ],
    )
    async def test_simples_completo(self, emissor, rota: str, campo: tuple[str | int, ...]) -> None:
        """Os campos de texto que o Simples completo trouxe passam pela mesma recusa, antes do motor."""
        previa = {
            "anexo": "I",
            "competencia": "2026-11",
            "rbt12": "300000.00",
            "receita_mes": "25000.00",
        }
        apuracao = {
            "competencia": "2026-11",
            "inicio_atividade": "2015-03-02",
            "receita_interna": "1000.00",
            "receita_externa": "0",
            "estabelecimentos": [
                {
                    "identificador": "matriz",
                    "uf": "SP",
                    "municipio": "3509502",
                    "parcelas": [
                        {
                            "atividade": "revenda",
                            "receita": "1000.00",
                            "subitem_lc116": "1.01",
                            "municipio_iss": "3509502",
                            "qualificacoes": [
                                {"tributo": "ICMS", "tipo": "substituicao_tributaria"}
                            ],
                        }
                    ],
                }
            ],
            "historico": [
                {"competencia": "2026-10", "receita_interna": "1000.00", "receita_externa": "0"}
            ],
        }
        corpo = previa if rota.endswith("previa") else apuracao
        resposta = await emissor["cliente"].post(rota, json=_com(corpo, campo, RUIM))
        caminho = "corpo" + "".join(
            f"[{parte}]" if isinstance(parte, int) else f".{parte}" for parte in campo
        )
        _recusado(resposta, caminho)
        # Controle: sem o caractere, o mesmo pedido chega ao motor (que pode recusar o valor, mas por outro motivo).
        controle = await emissor["cliente"].post(rota, json=_com(corpo, campo, "Texto livre"))
        assert controle.status_code != 500, controle.text
        assert controle.json().get("detalhes") != resposta.json()["detalhes"], controle.text
