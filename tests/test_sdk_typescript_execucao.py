"""O SDK TypeScript **executado** no Node, não só lido como texto.

Antes, `tests/test_cliente_typescript.py` só lia o `.ts` com expressão regular: método com corpo errado, URL mal
montada ou resposta mal decodificada passavam. Aqui o Node roda o código do SDK direto, pela remoção de tipos nativa
(Node 22.18 ou mais novo), sem compilar e sem baixar pacote:

1. `tests/sdk_typescript/rotas.mts`: cada método gerado de `ClienteNotas.rotas` (100% das rotas públicas do
   contrato) contra um `fetch` gravador, conferindo verbo, caminho, consulta, corpo e `Idempotency-Key`, e os ramos
   de decodificação (JSON, texto, binário, 204 e erro com `codigo`);
2. `tests/sdk_typescript/roteiro.mts`: o SDK contra o motor rodando num servidor local (uvicorn, banco de teste,
   NFS-e pelo transporte simulado): emitir, repetir com a mesma chave, consultar, cancelar, erro com status e
   `codigo`, e a assinatura de um aviso de webhook feita pelo próprio motor.

Sem Node na máquina o teste **falha** com a instrução, não pula: o CI instala o Node pela ação oficial.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from app.main import criar_app
from app.webhooks.assinatura import CABECALHO_ASSINATURA, cabecalhos
from scripts import gerar_sdk_rotas

from tests.test_fase2_certificado import SENHA, gerar_pfx

RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / "tests" / "sdk_typescript"
NODE_MINIMO = (22, 18)


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.fail(
            "Node.js não encontrado no PATH: o SDK TypeScript é executado neste teste e não há como pular. "
            f"Instale o Node {NODE_MINIMO[0]}.{NODE_MINIMO[1]} ou mais novo (o CI usa actions/setup-node)."
        )
    versao = subprocess.run([node, "--version"], capture_output=True, text=True, check=True).stdout
    numeros = tuple(int(n) for n in re.findall(r"\d+", versao)[:2])
    if numeros < NODE_MINIMO:
        pytest.fail(
            f"Node {versao.strip()} não remove tipos sozinho; o SDK TypeScript precisa do Node "
            f"{NODE_MINIMO[0]}.{NODE_MINIMO[1]} ou mais novo para rodar sem compilar."
        )
    return node


def _rodar_node(script: str, *argumentos: str, ambiente: dict[str, str] | None = None) -> dict:
    processo = subprocess.run(
        [_node(), "--disable-warning=ExperimentalWarning", str(PASTA / script), *argumentos],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, **(ambiente or {})},
        timeout=300,
        check=False,
    )
    assert processo.returncode == 0, f"node {script} falhou:\n{processo.stderr}\n{processo.stdout}"
    return json.loads(processo.stdout)


def test_node_ausente_falha_com_instrucao(monkeypatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _nome: None)
    with pytest.raises(pytest.fail.Exception, match=r"Node\.js não encontrado"):
        _node()


def test_node_antigo_falha_com_instrucao(monkeypatch) -> None:
    class Antigo:
        stdout = "v20.11.0\n"

    monkeypatch.setattr(shutil, "which", lambda _nome: "node")
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: Antigo())
    with pytest.raises(pytest.fail.Exception, match="não remove tipos"):
        _node()


def test_todo_metodo_gerado_executa_e_pede_a_rota_certa(tmp_path: Path) -> None:
    operacoes = gerar_sdk_rotas.operacoes(criar_app().openapi())
    entrada = tmp_path / "operacoes.json"
    entrada.write_text(
        json.dumps(
            [
                {
                    "nome_ts": o.nome_ts,
                    "metodo": o.metodo,
                    "caminho": o.caminho,
                    "parametros": list(o.parametros_caminho),
                    "corpo": o.corpo,
                    "idempotencia": o.idempotencia,
                }
                for o in operacoes
            ]
        ),
        encoding="utf-8",
    )
    saida = _rodar_node("rotas.mts", str(entrada))
    assert saida["total"] == len(operacoes)
    assert saida["falhas"] == []
    assert saida["ramos"] == {
        "sem_conteudo": True,
        "xml_texto": True,
        "markdown_texto": True,
        "pdf_binario": True,
        "erro_com_codigo": True,
        "erro_sem_json": True,
        "consulta_e_cabecalho": True,
    }


def test_metodos_do_impresso_mandam_a_largura_da_bobina() -> None:
    assert _rodar_node("largura.mts") == {
        "pedidos": [
            "/v2/nfce/documentos/pedido-1/pdf",
            "/v2/nfce/documentos/pedido-1/pdf?largura=58",
            "/v2/nfce/previa?largura=58",
            "/v2/cte/previa",
            "/v1/contingencia/CHAVE/representacao?via=consumidor",
            "/v1/contingencia/CHAVE/representacao?via=estabelecimento&largura=58",
        ]
    }


def test_abrangencia_dos_municipios_vai_na_consulta() -> None:
    assert _rodar_node("municipios.mts") == {"pedidos": ["/v1/municipios?abrangencia=todas&uf=GO"]}


def _porta_livre() -> int:
    with socket.socket() as sonda:
        sonda.bind(("127.0.0.1", 0))
        return int(sonda.getsockname()[1])


@pytest.fixture
def servidor(banco_limpo: str, tmp_path: Path):
    """O motor num processo uvicorn local, com o banco de teste limpo e o transporte da NFS-e simulado."""
    porta = _porta_livre()
    caminho_log = tmp_path / "uvicorn.log"
    log = caminho_log.open("w", encoding="utf-8")
    processo = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(porta),
            "--log-level",
            "warning",
        ],
        cwd=RAIZ,
        env={**os.environ, "NFSE_ADAPTER": "mock", "ENVIRONMENT": "test"},
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{porta}"
    try:
        limite = time.monotonic() + 90
        while True:
            assert processo.poll() is None, caminho_log.read_text(encoding="utf-8")
            try:
                if httpx.get(f"{url}/health/live", timeout=2).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            assert time.monotonic() < limite, "o servidor local não respondeu /health/live"
            time.sleep(0.2)
        yield url
    finally:
        processo.terminate()
        try:
            processo.wait(timeout=30)
        except subprocess.TimeoutExpired:
            processo.kill()
            processo.wait()
        log.close()


def test_roteiro_do_sdk_contra_o_motor(servidor: str, tmp_path: Path) -> None:
    pfx = tmp_path / "a1.pfx"
    pfx.write_bytes(gerar_pfx())
    segredo = "whsec-roteiro-sdk"
    corpo = json.dumps({"evento": "documento.autorizado", "invoice_id": "x"}).encode()
    instante = 1_800_000_000
    assinatura = cabecalhos(
        segredo.encode(), corpo, evento="documento.autorizado", entrega_id="e1", timestamp=instante
    )[CABECALHO_ASSINATURA]
    aviso = tmp_path / "aviso.json"
    aviso.write_text(
        json.dumps(
            {
                "segredo": segredo,
                "corpo_b64": base64.b64encode(corpo).decode(),
                "cabecalho": assinatura,
                "agora": instante + 10,
            }
        ),
        encoding="utf-8",
    )

    saida = _rodar_node(
        "roteiro.mts",
        ambiente={
            "NOTASBR_URL": servidor,
            "NOTASBR_PFX": str(pfx),
            "NOTASBR_PFX_SENHA": SENHA.decode(),
            "NOTASBR_WEBHOOK": str(aviso),
        },
    )

    assert saida["certificado"] is True, saida
    emitir = saida["emitir"]
    assert emitir["invoice_id"], saida
    assert emitir["repetida_mesmo_id"] is True and emitir["repetida_ja_existia"] is True, saida
    consultar = saida["consultar"]
    assert consultar["invoice_id"] == emitir["invoice_id"], saida
    assert consultar["rota_gerada_igual"] is True, saida
    assert saida["cancelar"]["status"] != consultar["status"], saida
    assert saida["erro"]["lancou"] is True and saida["erro"]["status"] == 404, saida
    assert saida["erro_autenticacao"] == {"lancou": True, "status": 401}, saida
    assert saida["capacidades_tem_modelos"] is True, saida
    assert saida["webhook"] == {"original": "aceito", "adulterado": "recusado"}, saida
