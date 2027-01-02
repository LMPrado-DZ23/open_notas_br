"""Cobertura de rotas dos dois SDKs, gerada do OpenAPI: 100% das rotas públicas têm método no Python e no TS.

A lista de casos sai do contrato do app (`criar_app().openapi()`) no momento da coleta, então cresce sozinha: rota
nova sem método reprova aqui, com o nome da rota no id do teste. Documento fiscal novo pelo `/v2/{modelo}/...` já
nasce coberto, porque o modelo é parâmetro do método.

O que se prova, por operação pública:

- existe o método gerado nos dois SDKs (`Cliente.rotas` e `ClienteNotas.rotas`);
- o método Python, chamado, pede exatamente o verbo e o caminho da rota, com o parâmetro de caminho codificado;
- as exclusões (`scripts.gerar_sdk_rotas.EXCLUIDAS`) ainda existem no contrato e têm motivo.

A execução do SDK TypeScript (Node) está em `tests/test_sdk_typescript_execucao.py`.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import pytest
from app.main import criar_app
from scripts import gerar_sdk_rotas

from notasbr.cliente import Cliente, ErroApi, Resposta, _multipart
from notasbr.rotas import Rotas

RAIZ = Path(__file__).resolve().parent.parent
TS = RAIZ / "clients" / "typescript" / "src" / "index.ts"

CONTRATO = criar_app().openapi()
OPERACOES = gerar_sdk_rotas.operacoes(CONTRATO)
IDS = [f"{o.metodo.upper()} {o.caminho}" for o in OPERACOES]


def test_gerado_em_dia_com_o_contrato() -> None:
    """`openapi.json` versionado e SDKs gerados batem; rota nova pede `python -m scripts.gerar_sdk_rotas`."""
    assert gerar_sdk_rotas.main(["--check"]) == 0


def test_toda_rota_do_contrato_e_publica_ou_excluida_com_motivo() -> None:
    publicas = {(o.metodo, o.caminho) for o in OPERACOES}
    for caminho, itens in CONTRATO["paths"].items():
        for metodo in itens:
            if metodo not in gerar_sdk_rotas.METODOS_HTTP:
                continue
            assert (metodo, caminho) in publicas or gerar_sdk_rotas.excluida(caminho), (
                metodo,
                caminho,
            )


@pytest.mark.parametrize("prefixo", sorted(gerar_sdk_rotas.EXCLUIDAS))
def test_exclusao_existe_no_contrato_e_tem_motivo(prefixo: str) -> None:
    assert gerar_sdk_rotas.EXCLUIDAS[prefixo].strip()
    assert any(gerar_sdk_rotas.excluida(c) for c in CONTRATO["paths"] if c.startswith(prefixo)), (
        f"exclusão sem rota no contrato: {prefixo}"
    )


def test_v2_por_modelo_coberto_nos_dois_sdks() -> None:
    """A família que a auditoria achou fora do SDK TS (`/v2/{modelo}/documentos`) está nos dois."""
    fonte = TS.read_text(encoding="utf-8")
    por_modelo = [o for o in OPERACOES if o.caminho.startswith("/v2/{modelo}/")]
    assert len(por_modelo) >= 13
    for op in por_modelo:
        assert callable(getattr(Rotas, op.nome_py, None)), op.nome_py
        assert f"  {op.nome_ts}(" in fonte, op.nome_ts


class TransporteGravador:
    def __init__(self, resposta: Resposta | None = None) -> None:
        self.chamadas: list[dict[str, Any]] = []
        self.resposta = resposta or Resposta(200, b"{}", {"content-type": "application/json"})

    def __call__(self, metodo, url, *, corpo, cabecalhos, timeout) -> Resposta:
        self.chamadas.append(
            {"metodo": metodo, "url": url, "corpo": corpo, "cabecalhos": cabecalhos}
        )
        return self.resposta


@pytest.mark.parametrize("op", OPERACOES, ids=IDS)
def test_rota_publica_tem_metodo_nos_dois_sdks(op: gerar_sdk_rotas.Operacao) -> None:
    assert callable(getattr(Rotas, op.nome_py, None)), f"{op.nome_py}() ausente no SDK Python"
    assert f"  {op.nome_ts}(" in TS.read_text(encoding="utf-8"), f"{op.nome_ts}() ausente no SDK TS"


@pytest.mark.parametrize("op", OPERACOES, ids=IDS)
def test_metodo_python_pede_o_verbo_e_o_caminho_da_rota(op: gerar_sdk_rotas.Operacao) -> None:
    transporte = TransporteGravador()
    cliente = Cliente("https://api.exemplo.com", "chave", transporte=transporte)
    metodo = getattr(cliente.rotas, op.nome_py)
    valores = {nome: f"v/{nome}?#" for nome in op.parametros_caminho}
    parametros = inspect.signature(metodo).parameters
    extras: dict[str, Any] = {}
    if "consulta" in parametros:
        extras["consulta"] = {"limite": 1, "vazio": None}
    if "corpo" in parametros:
        extras["corpo"] = {"a": 1}
    if "formulario" in parametros:
        extras["formulario"] = {"campo": "x"}
    if "idempotency_key" in parametros:
        extras["idempotency_key"] = "chave-1"

    assert metodo(*valores.values(), **extras) == {}

    (chamada,) = transporte.chamadas
    assert chamada["metodo"] == op.metodo.upper()
    partes = urlsplit(chamada["url"])
    esperado = op.caminho
    for nome, valor in valores.items():
        esperado = esperado.replace("{" + nome + "}", quote(valor, safe=""))
    assert partes.path == esperado
    assert partes.query == ("limite=1" if "consulta" in extras else "")
    if "idempotency_key" in extras:
        assert chamada["cabecalhos"]["Idempotency-Key"] == "chave-1"
    if "corpo" in extras:
        assert json.loads(chamada["corpo"]) == {"a": 1}


class TestChamadaDeRota:
    """Os ramos do executor comum (`Cliente._chamar_rota`), que todo método gerado usa."""

    def _cliente(self, resposta: Resposta) -> tuple[Cliente, TransporteGravador]:
        transporte = TransporteGravador(resposta)
        return Cliente("https://api.exemplo.com/", "chave", transporte=transporte), transporte

    def test_204_e_corpo_vazio_devolvem_none(self) -> None:
        cliente, _ = self._cliente(Resposta(204, b"", {}))
        assert cliente.rotas.get_version() is None
        cliente, _ = self._cliente(Resposta(200, b"", {"content-type": "application/json"}))
        assert cliente.rotas.get_version() is None

    def test_pdf_e_xml_devolvem_bytes(self) -> None:
        cliente, _ = self._cliente(Resposta(200, b"%PDF-1.7", {"content-type": "application/pdf"}))
        assert cliente.rotas.get_v2_recebidos_por_chave_pdf("1" * 44) == b"%PDF-1.7"

    def test_erro_preserva_o_codigo_do_catalogo(self) -> None:
        problema = {"status": 404, "detail": "não achei", "codigo": "RECURSO_NAO_ENCONTRADO"}
        cliente, _ = self._cliente(
            Resposta(404, json.dumps(problema).encode(), {"content-type": "application/json"})
        )
        with pytest.raises(ErroApi) as erro:
            cliente.rotas.get_v2_vendas_por_referencia("x")
        assert (erro.value.status, erro.value.codigo) == (404, "RECURSO_NAO_ENCONTRADO")

    def test_abrangencia_dos_municipios_vai_na_consulta(self) -> None:
        cliente, transporte = self._cliente(
            Resposta(200, b"{}", {"content-type": "application/json"})
        )
        cliente.rotas.get_v1_municipios(consulta={"abrangencia": "todas", "uf": "GO"})

        assert urlsplit(transporte.chamadas[0]["url"]).query == "abrangencia=todas&uf=GO"

    def test_cabecalho_explicito_vence_e_consulta_aceita_lista(self) -> None:
        cliente, transporte = self._cliente(
            Resposta(200, b"[]", {"content-type": "application/json"})
        )
        assert (
            cliente.rotas.get_v1_erros(
                consulta={"origem": ["SEFAZ", "MUNICIPIO"]}, cabecalhos={"Accept": "text/plain"}
            )
            == []
        )
        chamada = transporte.chamadas[0]
        assert urlsplit(chamada["url"]).query == "origem=SEFAZ&origem=MUNICIPIO"
        assert chamada["cabecalhos"]["Accept"] == "text/plain"
        assert chamada["corpo"] is None

    def test_formulario_vai_em_multipart_com_arquivo(self) -> None:
        cliente, transporte = self._cliente(
            Resposta(201, b"{}", {"content-type": "application/json"})
        )
        cliente.rotas.post_v1_me_certificados(
            formulario={"arquivo": ("c.pfx", b"\x00\x01", "application/x-pkcs12"), "senha": "s"}
        )
        chamada = transporte.chamadas[0]
        tipo = chamada["cabecalhos"]["Content-Type"]
        assert tipo.startswith("multipart/form-data; boundary=notasbr-")
        fronteira = tipo.split("boundary=", 1)[1].encode()
        corpo = chamada["corpo"]
        assert corpo.startswith(b"--" + fronteira + b"\r\n")
        assert corpo.endswith(b"--" + fronteira + b"--\r\n")
        assert (
            b'name="arquivo"; filename="c.pfx"\r\nContent-Type: application/x-pkcs12\r\n\r\n\x00\x01\r\n'
            in corpo
        )
        assert b'name="senha"\r\n\r\ns\r\n' in corpo

    def test_multipart_sozinho(self) -> None:
        corpo, tipo = _multipart({"a": "b"})
        fronteira = tipo.split("boundary=", 1)[1]
        assert (
            corpo
            == (
                f'--{fronteira}\r\nContent-Disposition: form-data; name="a"\r\n\r\nb\r\n--{fronteira}--\r\n'
            ).encode()
        )
