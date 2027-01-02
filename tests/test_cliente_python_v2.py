"""Cliente Python do contrato v2 (ONB-002/003): um método por operação, o mesmo para todo modelo com motor."""

from __future__ import annotations

import json
from typing import Any

import pytest
from app.api.v2.transportes import DOCUMENTOS

from notasbr import Cliente, ErroDeRede
from notasbr.cliente import Resposta

REF = "a" * 32
BASE = "https://api.exemplo.test"
DOC = f"/v2/mdfe/documentos/{REF}"


class Sonda:
    def __init__(self, corpo: bytes) -> None:
        self.corpo = corpo
        self.pedidos: list[tuple[str, str, Any, dict[str, str]]] = []

    def __call__(self, metodo, url, *, corpo, cabecalhos, timeout):
        self.pedidos.append((metodo, url.removeprefix(BASE), corpo, cabecalhos))
        return Resposta(status=200, corpo=self.corpo, cabecalhos={})


def _cliente(corpo: bytes = b"{}") -> tuple[Cliente, Sonda]:
    sonda = Sonda(corpo)
    return Cliente(base_url=BASE, api_key="k" * 32, transporte=sonda), sonda


def _enviado(corpo: Any) -> Any:
    return json.loads(corpo) if isinstance(corpo, bytes | str) else corpo


def test_emitir_leva_a_referencia_no_corpo_e_no_cabecalho() -> None:
    cliente, sonda = _cliente(b'{"estado": "autorizado"}')
    assert cliente.emitir_v2("mdfe", REF, {"ambiente": "homologacao"})["estado"] == "autorizado"
    metodo, caminho, corpo, cabecalhos = sonda.pedidos[0]
    assert (metodo, caminho) == ("POST", "/v2/mdfe/documentos")
    assert _enviado(corpo) == {"ambiente": "homologacao", "referencia": REF}
    assert cabecalhos["Idempotency-Key"] == REF


@pytest.mark.parametrize("doc", DOCUMENTOS, ids=lambda doc: str(doc.modelo))
def test_emitir_transporte_com_o_exemplo_do_openapi_manda_o_corpo_do_contrato(doc) -> None:
    """O exemplo que o SDK aponta sai como veio, sem conversão, e é o corpo em tags que a rota aceita."""
    exemplo = doc.em_tags.model_json_schema()["example"]
    cliente, sonda = _cliente(b'{"estado": "autorizado"}')
    cliente.emitir_v2(str(doc.modelo), REF, exemplo)
    _, caminho, corpo, _ = sonda.pedidos[0]
    assert caminho == f"/v2/{doc.modelo}/documentos"
    assert _enviado(corpo) == {**exemplo, "referencia": REF}
    doc.em_tags.model_validate(_enviado(corpo)).converter(doc.pedido)


def test_emitir_sem_referencia_nao_sai() -> None:
    cliente, sonda = _cliente()
    with pytest.raises(ValueError, match="referencia"):
        cliente.emitir_v2("cte", "", {})
    assert sonda.pedidos == []


@pytest.mark.parametrize(
    ("nome", "argumentos", "http", "caminho"),
    [
        ("documento_v2", (), "GET", DOC),
        ("reconsultar_v2", (), "POST", f"{DOC}/reconsultar"),
        (
            "reconsultar_evento_v2",
            ("evento-0001",),
            "POST",
            f"{DOC}/eventos/evento-0001/reconsultar",
        ),
    ],
)
def test_leitura_e_reconsulta(nome, argumentos, http, caminho) -> None:
    cliente, sonda = _cliente(b'{"estado": "x"}')
    assert getattr(cliente, nome)("mdfe", REF, *argumentos) == {"estado": "x"}
    assert sonda.pedidos[0][:2] == (http, caminho)


def test_evento_e_linha_do_tempo() -> None:
    cliente, sonda = _cliente()
    cliente.pedir_evento_v2("mdfe", REF, "encerramento", "evento-0001", {"municipio_ibge": "1"})
    assert sonda.pedidos[0][:2] == ("POST", f"{DOC}/eventos")
    assert _enviado(sonda.pedidos[0][2]) == {
        "tipo": "encerramento",
        "idempotencia": "evento-0001",
        "dados": {"municipio_ibge": "1"},
    }
    cliente, _ = _cliente(b'[{"tipo": "encerramento"}]')
    assert cliente.eventos_v2("mdfe", REF) == [{"tipo": "encerramento"}]


@pytest.mark.parametrize(
    ("nome", "argumentos", "corpo", "caminho"),
    [
        ("xml_v2", (), b"<mdfeProc/>", f"{DOC}/xml"),
        ("pdf_v2", (), b"%PDF-1.7", f"{DOC}/pdf"),
        (
            "xml_evento_v2",
            ("encerramento",),
            b"<procEventoMDFe/>",
            f"{DOC}/eventos/encerramento/1/xml",
        ),
    ],
)
def test_arquivo_no_tipo_certo_ou_erro(nome, argumentos, corpo, caminho) -> None:
    cliente, sonda = _cliente(corpo)
    assert getattr(cliente, nome)("mdfe", REF, *argumentos) == corpo
    assert sonda.pedidos[0][:2] == ("GET", caminho)
    cliente, _ = _cliente(b"{}")
    with pytest.raises(ErroDeRede):
        getattr(cliente, nome)("mdfe", REF, *argumentos)


def test_modelos_do_cliente_sao_os_que_tem_motor_no_v2() -> None:
    """O tipo `ModeloV2` do TypeScript e a docstring do `emitir_v2` citam todo modelo com motor, e só eles."""
    import re
    from pathlib import Path

    from app.contrato_v2.modelos import MODELOS

    com_motor = {str(modelo) for modelo, cfg in MODELOS.items() if cfg.motor_v2}
    ts = Path("clients/typescript/src/index.ts").read_text(encoding="utf-8")
    uniao = re.search(r"export type ModeloV2 =(.*?);", ts, re.S)
    assert uniao is not None
    assert set(re.findall(r'"([^"]+)"', uniao.group(1))) == com_motor
    citados = set(re.findall(r"`([a-z0-9-]+)`", Cliente.emitir_v2.__doc__ or ""))
    assert citados & {str(modelo) for modelo in MODELOS} == com_motor


@pytest.mark.parametrize("largura", ["80", "58"])
def test_pdf_do_cupom_leva_a_largura_da_bobina(largura: str) -> None:
    cliente, sonda = _cliente(b"%PDF-1.7")
    cliente.pdf_v2("nfce", REF, largura=largura)
    assert sonda.pedidos[0][:2] == ("GET", f"/v2/nfce/documentos/{REF}/pdf?largura={largura}")


@pytest.mark.parametrize(
    ("opcoes", "consulta"),
    [({}, ""), ({"formato": "cupom", "largura": "58"}, "?formato=cupom&largura=58")],
)
def test_previa_manda_o_pedido_e_devolve_o_pdf(opcoes: dict[str, str], consulta: str) -> None:
    cliente, sonda = _cliente(b"%PDF-1.7")
    assert cliente.previa_v2("nfce", {"referencia": REF}, **opcoes) == b"%PDF-1.7"
    assert sonda.pedidos[0][:2] == ("POST", f"/v2/nfce/previa{consulta}")
    cliente, _ = _cliente(b"{}")
    with pytest.raises(ErroDeRede):
        cliente.previa_v2("nfce", {"referencia": REF})
