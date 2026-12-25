"""Observabilidade (V7 §11/§13, E15): métricas com rótulo fiel, log sem PII e o que a varredura prova.

O que se prova aqui:

- o rótulo de rota da métrica e do log é o **template completo** (`/v1/x/{id}`): `/v1/x` e `/v2/x` não se
  misturam, identificador cru nunca vira rótulo, e `/metrics` fora da conta;
- erro não tratado entra na métrica como 500 (antes ficava de fora: o erro mais grave sumia da série);
- o histograma é cumulativo **uma vez** (o bucket não passa do total);
- uma emissão sintética completa (emitir, cancelar, consultar, credencial inválida, upload de certificado)
  sob `LOG_LEVEL=DEBUG` e o formatador de produção não deixa CPF, CNPJ, e-mail, chave de API, senha de
  certificado nem o `.pfx` no log;
- a própria varredura enxerga: cada categoria tem controle positivo, e religar o log do `signxml` em DEBUG
  (o vazamento que existia) faz a conferência da mesma nota reprovar.

Não se prova: tracing (ADR 0003 mantém a decisão de não instalar OpenTelemetry sem coletor), nem o conteúdo
de log de infraestrutura fora do processo (proxy, banco, contêiner).
"""

from __future__ import annotations

import base64
import io
import logging
import re

import pytest
from app.core.logging import BIBLIOTECAS_QUE_VAZAM_DADO, FormatadorJSON, configurar_logging
from app.core.metrics import FAIXAS_SEGUNDOS, ROTA_DESCONHECIDA, Registro, registro
from app.db.models.invoice import FiscalDocument
from app.db.session import obter_engine
from app.main import MiddlewareRequisicao, criar_app
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from notasbr import Severidade, auditar_bytes
from tests.operacao_comum import (
    CNPJ_SINTETICO,
    CPF_SINTETICO,
    EMAIL_SINTETICO,
    achados_de_pii,
    cancelar_nfe,
    emitir_nfe,
)
from tests.test_fase2_certificado import SENHA, gerar_pfx


@pytest.fixture(autouse=True)
async def _registro_limpo():
    """Zera a série e descarta o pool: rota autenticada abre conexão no loop do teste, e conexão deixada
    para trás segura lock e trava o `TRUNCATE` do teste seguinte."""
    from app.db.session import dispose_engine, reset_engine

    registro.limpar()
    yield
    registro.limpar()
    await dispose_engine()
    reset_engine()


def _app_com_dois_prefixos() -> FastAPI:
    """App mínimo com o mesmo caminho sob `/v1` e `/v2` (o caso que o rótulo antigo misturava)."""
    app = FastAPI()
    app.add_middleware(MiddlewareRequisicao)

    def roteador() -> APIRouter:
        r = APIRouter()

        @r.get("/itens/{item}")
        async def item(item: str) -> dict[str, str]:
            return {"item": item}

        @r.get("/lotes/{numero:int}")
        async def lote(numero: int) -> dict[str, int]:
            return {"numero": numero}

        @r.get("/arquivos/{caminho:path}")
        async def arquivo(caminho: str) -> dict[str, str]:
            return {"caminho": caminho}

        @r.get("/explode")
        async def explode() -> None:
            raise RuntimeError("falha proposital")

        # Por último: o coringa casa tudo que as rotas acima não casaram.
        @r.get("/{resto:path}")
        async def coringa(resto: str) -> dict[str, str]:
            return {"resto": resto}

        return r

    app.include_router(roteador(), prefix="/v1")
    app.include_router(roteador(), prefix="/v2")
    return app


def _series() -> dict[tuple[str, str, str], int]:
    return {chave: serie.total for chave, serie in registro.series().items()}


class TestRotulo:
    async def test_v1_e_v2_nao_se_misturam_e_o_id_nao_vira_rotulo(self) -> None:
        async with AsyncClient(
            transport=ASGITransport(app=_app_com_dois_prefixos()), base_url="http://t"
        ) as http:
            for caminho in ("/v1/itens/abc", "/v1/itens/def", "/v2/itens/ghi"):
                assert (await http.get(caminho)).status_code == 200

        assert _series() == {
            ("GET", "/v1/itens/{item}", "200"): 2,
            ("GET", "/v2/itens/{item}", "200"): 1,
        }

    async def test_conversor_que_muda_o_texto_e_caminho_com_barras(self) -> None:
        async with AsyncClient(
            transport=ASGITransport(app=_app_com_dois_prefixos()), base_url="http://t"
        ) as http:
            # `007` vira o inteiro 7: o rótulo não pode depender de reconstruir o texto pelo valor.
            assert (await http.get("/v1/lotes/007")).status_code == 200
            assert (await http.get("/v2/arquivos/a/b/c.xml")).status_code == 200

        assert _series() == {
            ("GET", "/v1/lotes/{numero}", "200"): 1,
            ("GET", "/v2/arquivos/{caminho}", "200"): 1,
        }

    async def test_rota_que_comeca_por_parametro_de_caminho_mantem_o_prefixo(self) -> None:
        """`/{resto:path}` sob `/v1`: o regex da rota casa já na primeira `/` e engolia o prefixo (`/{resto}`)."""
        async with AsyncClient(
            transport=ASGITransport(app=_app_com_dois_prefixos()), base_url="http://t"
        ) as http:
            assert (await http.get("/v1/qualquer")).status_code == 200
            assert (await http.get("/v2/a/b/c.xml")).status_code == 200

        assert _series() == {
            ("GET", "/v1/{resto}", "200"): 1,
            ("GET", "/v2/{resto}", "200"): 1,
        }

    async def test_sem_rota_o_rotulo_e_desconhecida_e_metrics_nao_conta(self) -> None:
        app = criar_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
            assert (await http.get("/v2/nao-existe/52261211222333000181")).status_code == 404
            await http.get("/metrics")

        assert _series() == {("GET", ROTA_DESCONHECIDA, "404"): 1}

    async def test_app_real_health_com_e_sem_prefixo_sao_series_distintas(self) -> None:
        app = criar_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
            await http.get("/health/live")
            await http.get("/v1/health/live")
            await http.get("/v1/emissoes/00000000-0000-0000-0000-000000000000")

        rotas = {rota for (_, rota, _) in _series()}
        assert rotas == {"/health/live", "/v1/health/live", "/v1/emissoes/{invoice_id}"}

    async def test_log_da_requisicao_usa_o_template_e_nao_o_caminho_cru(self, caplog) -> None:
        caplog.set_level(logging.INFO, logger="app.main")
        async with AsyncClient(
            transport=ASGITransport(app=_app_com_dois_prefixos()), base_url="http://t"
        ) as http:
            await http.get("/v2/itens/52261211222333000181")

        registros = [r for r in caplog.records if r.getMessage() == "requisicao"]
        assert [r.rota for r in registros] == ["/v2/itens/{item}"]  # type: ignore[attr-defined]
        assert "52261211222333000181" not in caplog.text


class TestErroNaoTratado:
    async def test_excecao_entra_na_metrica_como_500_e_no_log_com_o_template(self, caplog) -> None:
        caplog.set_level(logging.ERROR, logger="app.main")
        async with AsyncClient(
            transport=ASGITransport(app=_app_com_dois_prefixos()), base_url="http://t"
        ) as http:
            with pytest.raises(RuntimeError):
                await http.get("/v1/explode")

        assert _series() == {("GET", "/v1/explode", "500"): 1}
        falha = next(r for r in caplog.records if r.getMessage() == "requisicao_falhou")
        assert falha.rota == "/v1/explode"  # type: ignore[attr-defined]


class TestCabecalhosNoErro500:
    async def test_500_de_excecao_nao_tratada_sai_com_request_id_e_traceparent(self) -> None:
        """O 500 vem do `ServerErrorMiddleware`, fora do middleware de requisição: antes saía sem os dois."""
        app = criar_app()

        @app.get("/explode-de-verdade")
        async def explode() -> None:
            raise RuntimeError("segredo-da-excecao")

        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t"
        ) as http:
            resposta = await http.get(
                "/explode-de-verdade",
                headers={
                    "X-Request-ID": "req-500",
                    "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
                },
            )

        assert resposta.status_code == 500
        assert resposta.headers["X-Request-ID"] == "req-500"
        assert re.match(
            r"^00-4bf92f3577b34da6a3ce929d0e0e4736-[0-9a-f]{16}-01$",
            resposta.headers["traceparent"],
        )
        assert resposta.headers["content-type"].startswith("application/problem+json")
        assert resposta.json()["status"] == 500
        assert "segredo-da-excecao" not in resposta.text
        assert _series() == {("GET", "/explode-de-verdade", "500"): 1}

    async def test_sem_contexto_o_500_sai_sem_cabecalhos_em_vez_de_quebrar(self) -> None:
        from starlette.requests import Request

        handler = criar_app().exception_handlers[Exception]
        requisicao = Request(
            {"type": "http", "method": "GET", "path": "/", "headers": [], "state": {}}
        )

        resposta = await handler(requisicao, RuntimeError("x"))

        assert resposta.status_code == 500
        assert "x-request-id" not in resposta.headers and "traceparent" not in resposta.headers


class TestHistograma:
    @staticmethod
    def _buckets(texto: str) -> dict[str, int]:
        achados = re.findall(r'_bucket\{[^}]*le="([^"]+)"\} (\d+)', texto)
        return {limite: int(valor) for limite, valor in achados}

    def test_amostra_conta_uma_vez_e_nenhum_bucket_passa_do_total(self) -> None:
        r = Registro()
        r.observar(metodo="GET", rota="/x", status=200, segundos=0.16)

        buckets = self._buckets(r.renderizar())
        assert buckets["0.1"] == 0
        # 0,16 s cabe a partir da faixa de 0,2 e **fica** em 1 nas seguintes (cumulativo uma única vez).
        assert [buckets[f"{limite:g}"] for limite in FAIXAS_SEGUNDOS if limite >= 0.2] == [1] * 6
        assert buckets["+Inf"] == 1

    def test_varias_amostras_sao_monotonicas_e_limitadas_pelo_total(self) -> None:
        r = Registro()
        for segundos in (0.01, 0.07, 0.25, 0.25, 0.9, 4.0, 9.0):
            r.observar(metodo="GET", rota="/x", status=200, segundos=segundos)

        buckets = self._buckets(r.renderizar())
        valores = [buckets[f"{limite:g}"] for limite in FAIXAS_SEGUNDOS]
        assert valores == sorted(valores)
        assert valores == [1, 2, 2, 4, 4, 5, 5, 6]
        assert buckets["+Inf"] == 7  # a de 9 s só aparece no +Inf


# ---------------------------------------------------------------------------------------------------------
# Log sem PII
# ---------------------------------------------------------------------------------------------------------

#: Montado em duas partes: o varredor de segredos do repositório (corretamente) recusa um bloco PEM literal.
_CABECALHO_PEM = "-----" + "BEGIN "
PFX_SINTETICO = gerar_pfx()
LITERAIS = {
    "senha_do_certificado": SENHA.decode(),
    "pfx_base64": base64.b64encode(PFX_SINTETICO).decode()[:80],
    "pfx_hex": PFX_SINTETICO.hex()[:80],
    "cpf_literal": CPF_SINTETICO,
    "email_literal": EMAIL_SINTETICO,
    "nome_do_destinatario": "Consumidor Operacao",
}


class TestVarreduraDePii:
    """A varredura precisa enxergar o que procura: sem controle positivo, um teste verde não prova nada."""

    @pytest.mark.parametrize(
        ("texto", "esperado"),
        [
            (f"destinatario {CPF_SINTETICO}", ["cpf"]),
            ("destinatario 111.444.777-35", ["cpf"]),
            (f"emitente {CNPJ_SINTETICO}", ["cnpj"]),
            ("emitente 11.222.333/0001-81", ["cnpj"]),
            (f"contato {EMAIL_SINTETICO}", ["email"]),
            ("X-API-Key: nb_" + "a1B2c3D4e5F6g7H8i9J0kLmN", ["chave_api"]),
            ("X-API-Key: nbc_" + "a1B2c3D4e5F6g7H8i9J0kLmN", ["chave_api"]),
            (_CABECALHO_PEM + "PRIVATE KEY-----", ["pem"]),
            (_CABECALHO_PEM + "CERTIFICATE-----", ["pem"]),
        ],
    )
    def test_cada_categoria_e_detectada(self, texto: str, esperado: list[str]) -> None:
        assert achados_de_pii(texto) == esperado

    def test_literal_de_segredo_e_detectado(self) -> None:
        assert achados_de_pii("senha=hunter2", {"senha": "hunter2"}) == ["senha"]

    def test_numeros_que_nao_sao_documento_nao_geram_falso_alarme(self) -> None:
        # Chave de acesso (44 dígitos), CPF/CNPJ com dígito verificador errado e carimbo de tempo.
        limpo = (
            "chave 52261211222333000181550010000000011000000019 "
            "cpf 11144477700 cnpj 11222333000100 ts 2026-12-14T09:15:23.833525+00:00 duracao 196.0"
        )
        assert achados_de_pii(limpo) == []

    @pytest.mark.parametrize(
        ("campo", "valor"),
        [
            # Os dois saíram no CI: 11 algarismos seguidos, com dígito verificador de CPF válido, por sorteio.
            ("request_id", "9d4798e16666445791d4b789da3fda4f"),
            ("request_id", "29663008334c4b11a1635f7c13ab1d0f"),
            ("span_id", f"a{CPF_SINTETICO}bcde"),
            ("tenant_id", f"a1114447-4777-4354-8000-a{CPF_SINTETICO}"),
        ],
    )
    def test_identificador_aleatorio_do_log_nao_e_cpf(self, campo: str, valor: str) -> None:
        linha = f'{{"mensagem": "requisicao", "{campo}": "{valor}", "status": 200}}'
        assert achados_de_pii(linha) == []
        assert achados_de_pii(f'{{"mensagem": "{valor}"}}') == ["cpf"], "só o campo do log é isento"

    @pytest.mark.parametrize("campo", ["request_id", "trace_id", "span_id", "tenant_id"])
    def test_cpf_dentro_do_campo_de_identificador_ainda_e_detectado(self, campo: str) -> None:
        assert achados_de_pii(f'{{"{campo}": "{CPF_SINTETICO}"}}') == ["cpf"]
        assert achados_de_pii(f'{{"{campo}": "pedido {CPF_SINTETICO} x"}}') == ["cpf"]


@pytest.fixture
def capturar_log():
    """Log como em produção: `configurar_logging` em DEBUG e o formatador JSON, capturado em memória."""
    raiz = logging.getLogger()
    nivel, manipuladores = raiz.level, list(raiz.handlers)
    niveis = {nome: logging.getLogger(nome).level for nome in BIBLIOTECAS_QUE_VAZAM_DADO}

    configurar_logging("DEBUG", json_output=True)
    destino = io.StringIO()
    manipulador = logging.StreamHandler(destino)
    manipulador.setFormatter(FormatadorJSON())
    raiz.addHandler(manipulador)

    yield destino

    raiz.setLevel(nivel)
    for atual in list(raiz.handlers):
        raiz.removeHandler(atual)
    for original in manipuladores:
        raiz.addHandler(original)
    for nome, valor in niveis.items():
        logging.getLogger(nome).setLevel(valor)


async def _emissao_sintetica_completa(cliente, tenant_pronto, transporte_falso) -> None:
    """Emite, cancela, consulta, erra a credencial, erra o corpo e envia um certificado."""
    cabecalho = tenant_pronto["cabecalho"]
    corpo = await emitir_nfe(cliente, cabecalho, transporte_falso, idem="idem-operacao-0001")
    assert (await cliente.get("/v1/nfe/documentos", headers=cabecalho)).status_code == 200
    danfe = await cliente.get(f"/v1/nfe/{corpo['chave']}/danfe", headers=cabecalho)
    # O dublê de autorização não devolve um `procNFe` válido: a rota recusa (409) e esse caminho de erro
    # também passa pelo log, que é o que interessa aqui.
    assert danfe.status_code in (200, 409), danfe.text
    await cancelar_nfe(cliente, cabecalho, transporte_falso, corpo["chave"])
    # Credencial inválida (o valor da chave errada não pode aparecer no log) e corpo inválido.
    errada = await cliente.get(
        "/v1/nfe/documentos", headers={"X-API-Key": "nb_chave-errada-000000000000"}
    )
    assert errada.status_code == 401
    invalido = await cliente.post(
        "/v1/nfe/emitir",
        json={"emitente": {}},
        headers={**cabecalho, "Idempotency-Key": "idem-operacao-0002"},
    )
    assert invalido.status_code == 422
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", PFX_SINTETICO, "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1-operacao"},
        headers=cabecalho,
    )
    assert enviado.status_code in (200, 201, 409), enviado.text


class TestLogSemPiiNaEmissao:
    async def test_emissao_sintetica_nao_deixa_pii_nem_segredo_no_log(
        self, cliente, tenant_pronto, transporte_falso, capturar_log
    ) -> None:
        await _emissao_sintetica_completa(cliente, tenant_pronto, transporte_falso)

        saida = capturar_log.getvalue()
        linhas = saida.splitlines()
        # A varredura só vale se o log existe: as requisições da emissão aparecem, com o template.
        rotas = {
            re.search(r'"rota": "([^"]+)"', linha).group(1) for linha in linhas if '"rota"' in linha
        }  # type: ignore[union-attr]
        assert {"/v1/nfe/emitir", "/v1/nfe/{chave}/cancelar", "/v1/nfe/documentos"} <= rotas
        assert len(linhas) >= 6

        literais = {
            **LITERAIS,
            "chave_api_literal": tenant_pronto["cabecalho"]["X-API-Key"],
            "chave_api_errada": "nb_chave-errada-000000000000",
        }
        assert achados_de_pii(saida, literais) == []

    async def test_controle_negativo_log_do_signxml_em_debug_reprova_a_varredura(
        self, cliente, tenant_pronto, transporte_falso, capturar_log, sessao_db
    ) -> None:
        """É o vazamento que existia: `signxml` em DEBUG imprime o XML canonicalizado inteiro.

        A NF-e já não é assinada por ele, mas ainda é conferida (auditoria e `procNFe` recebido).
        """
        logging.getLogger("signxml").setLevel(logging.DEBUG)

        await _emissao_sintetica_completa(cliente, tenant_pronto, transporte_falso)
        assinado = (await sessao_db.execute(select(FiscalDocument.xml_assinado))).scalar_one()
        assert auditar_bytes(assinado.encode()).por_severidade(Severidade.ERRO) == []

        achados = achados_de_pii(capturar_log.getvalue(), LITERAIS)
        assert {"cnpj", "cpf_literal", "nome_do_destinatario"} <= set(achados)

    async def test_log_do_sqlalchemy_em_info_sai_sem_os_parametros(
        self, cliente, tenant_pronto, transporte_falso, capturar_log
    ) -> None:
        """Mesmo que alguém ligue o log de SQL, o engine do app esconde os parâmetros (`hide_parameters`)."""
        logging.getLogger("sqlalchemy.engine.Engine").setLevel(logging.INFO)

        await _emissao_sintetica_completa(cliente, tenant_pronto, transporte_falso)

        saida = capturar_log.getvalue()
        assert "INSERT INTO fiscal_documents" in saida, (
            "o log de SQL precisa existir para a prova valer"
        )
        assert achados_de_pii(saida, LITERAIS) == []

    async def test_controle_negativo_log_do_sqlalchemy_com_parametros_reprova_a_varredura(
        self, cliente, tenant_pronto, transporte_falso, capturar_log
    ) -> None:
        """O outro vazamento: sem `hide_parameters`, `sqlalchemy.engine` em INFO grava o XML inteiro nos parâmetros."""
        logging.getLogger("sqlalchemy.engine.Engine").setLevel(logging.INFO)
        obter_engine().sync_engine.hide_parameters = False

        await _emissao_sintetica_completa(cliente, tenant_pronto, transporte_falso)

        assert "cnpj" in achados_de_pii(capturar_log.getvalue(), LITERAIS)
