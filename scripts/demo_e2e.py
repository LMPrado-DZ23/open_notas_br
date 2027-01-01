"""Demonstração fim-a-fim do open_notas_br, contra a API rodando.

Percorre o caminho completo que o critério de go-live exige:

    criar tenant -> configuração fiscal -> upload do A1 -> emitir NFS-e
    -> DANFSe local -> aviso (webhook) da nota -> apuração -> guia

Uso: gere o A1 de teste, suba a API confiando na raiz dele e rode::

    python -m scripts.gerar_a1_de_teste --cnpj 11222333000181
    export CERTIFICADO_RAIZES_SINTETICAS_PEM="$(cat a1-de-teste/raiz.pem)"
    export NFSE_ADAPTER=mock SIMULACAO_FISCAL_HABILITADA=true    # a guia do passo 10 só existe na simulação
    export ADMIN_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"    # cria a empresa
    docker compose up -d --build
    python -m scripts.demo_e2e

O motor recusa webhook para endereço interno, então um receptor nesta máquina não recebe nada. Sem
`DEMO_WEBHOOK_URL`, a demo confere que o aviso da nota entrou na fila de entregas, para um endereço reservado que não
existe (`.invalid`): nada sai para fora. Com um endereço público que chegue a este computador na porta
`DEMO_WEBHOOK_PORT`, informe-o em `DEMO_WEBHOOK_URL`: ela recebe o aviso e confere a assinatura e o corpo.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import pathlib
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import httpx

BASE = os.environ.get("DEMO_API_URL", "http://127.0.0.1:8081")
PORTA_RECEPTOR = int(os.environ.get("DEMO_WEBHOOK_PORT", "8899"))
#: Endereço público que chega ao receptor desta máquina. Vazio, a entrega é só conferida na fila.
URL_PUBLICA_DO_RECEPTOR = os.environ.get("DEMO_WEBHOOK_URL", "")
URL_SEM_RECEPTOR = "https://receptor.invalid/hook"
VERDE, VERMELHO, AMARELO, ZERAR = "\033[32m", "\033[31m", "\033[33m", "\033[0m"


def ok(mensagem: str) -> None:
    print(f"{VERDE}  OK{ZERAR} {mensagem}")


def falha(mensagem: str) -> None:
    print(f"{VERMELHO}  FALHOU{ZERAR} {mensagem}")


def passo(titulo: str) -> None:
    print(f"\n{AMARELO}== {titulo}{ZERAR}")


def ler_a1_de_teste() -> tuple[bytes, str]:
    """O A1 do CNPJ da demo, gerado antes por `scripts/gerar_a1_de_teste.py` (a API precisa confiar na raiz dele)."""
    pasta = pathlib.Path(os.environ.get("A1_DE_TESTE", "a1-de-teste"))
    return (pasta / "11222333000181.pfx").read_bytes(), (pasta / "senha.txt").read_text("ascii")


class Receptor:
    """Servidor HTTP mínimo que valida a assinatura de cada webhook recebido."""

    def __init__(self) -> None:
        self.recebidos: list[dict[str, Any]] = []
        self.segredo = b""
        self._servidor: HTTPServer | None = None
        self._thread: threading.Thread | None = None

    def iniciar(self) -> None:
        receptor = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                tamanho = int(self.headers.get("Content-Length", "0"))
                corpo = self.rfile.read(tamanho)
                cabecalho = self.headers.get("X-Notasbr-Signature", "")
                valida = False
                try:
                    partes = dict(item.split("=", 1) for item in cabecalho.split(","))
                    momento = int(partes["t"])
                    esperada = hmac.new(
                        receptor.segredo, f"{momento}.".encode() + corpo, hashlib.sha256
                    ).hexdigest()
                    valida = hmac.compare_digest(esperada, partes["v1"])
                except Exception:
                    valida = False
                receptor.recebidos.append(
                    {
                        "evento": self.headers.get("X-Notasbr-Event", ""),
                        "assinatura_valida": valida,
                        "payload": json.loads(corpo or b"{}"),
                    }
                )
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, formato: str, *args: object) -> None:
                return

        # 0.0.0.0 para aceitar a conexão que chega de fora.
        self._servidor = HTTPServer(("0.0.0.0", PORTA_RECEPTOR), Handler)
        self._thread = threading.Thread(target=self._servidor.serve_forever, daemon=True)
        self._thread.start()

    def parar(self) -> None:
        if self._servidor:
            self._servidor.shutdown()


def main() -> int:
    sucessos = 0
    total = 0

    def checar(condicao: bool, mensagem: str) -> None:
        nonlocal sucessos, total
        total += 1
        if condicao:
            sucessos += 1
            ok(mensagem)
        else:
            falha(mensagem)

    with httpx.Client(base_url=BASE, timeout=30.0) as http:
        passo("0. API no ar")
        saude = http.get("/health")
        checar(saude.status_code == 200, f"GET /health -> {saude.status_code}")

        # Recusa antes de qualquer escrita: este roteiro emite NFS-e. Se o adaptador for real,
        # ele emitiria documento fiscal de verdade — a demo não tem autorização para isso.
        adaptador = (saude.json() if saude.status_code == 200 else {}).get("nfse_adapter")
        if adaptador != "mock":
            falha(
                f"NFSE_ADAPTER={adaptador!r} nesta instância; a demo exige 'mock'. "
                "Suba com NFSE_ADAPTER=mock: rodar assim emitiria NFS-e real."
            )
            return 2

        passo("1. Criar tenant")
        slug = f"demo-e2e-{int(time.time())}"
        token = os.environ.get("ADMIN_API_TOKEN")
        criado = http.post(
            "/v1/tenants",
            json={"slug": slug, "nome": "Demo E2E LTDA"},
            headers={"X-Admin-Token": token} if token else {},
        )
        checar(criado.status_code == 201, f"POST /v1/tenants -> {criado.status_code}")
        if criado.status_code != 201:
            print(criado.text)
            return 1
        tenant = criado.json()
        chave_api = tenant["api_key"]
        cabecalho = {"X-API-Key": chave_api}
        checar(bool(chave_api), "API key devolvida uma única vez")

        passo("2. Configuração fiscal")
        config = http.put(
            "/v1/me/config-fiscal",
            headers=cabecalho,
            json={
                "simples_nacional": True,
                "regime_tributario": 1,
                "municipio_ibge": "3550308",
                "uf": "SP",
                "ambiente": "homologacao",
                "codigo_tributacao_nacional": "010701",
                "serie_dps": "1",
                "aliquota_iss": 0.05,
                "regime_inicio": "2020-01-01",
            },
        )
        checar(config.status_code == 200, f"PUT /v1/me/config-fiscal -> {config.status_code}")

        passo("3. Upload do certificado A1 de teste")
        pfx, senha = ler_a1_de_teste()
        certificado = http.post(
            "/v1/me/certificados",
            headers=cabecalho,
            files={"arquivo": ("demo.pfx", pfx, "application/x-pkcs12")},
            data={"senha": senha, "apelido": "demo-e2e"},
        )
        checar(
            certificado.status_code == 201, f"POST /v1/me/certificados -> {certificado.status_code}"
        )
        if certificado.status_code == 201:
            dados_cert = certificado.json()
            checar(
                dados_cert.get("cnpj") == "11222333000181",
                f"CNPJ extraído do certificado: {dados_cert.get('cnpj')}",
            )

        passo("4. Webhook configurado com segredo")
        url_do_webhook = URL_PUBLICA_DO_RECEPTOR or URL_SEM_RECEPTOR
        receptor = Receptor()
        if URL_PUBLICA_DO_RECEPTOR:
            receptor.iniciar()
        try:
            webhook = http.post(
                "/v1/me/webhook",
                headers=cabecalho,
                json={"url": url_do_webhook},
            )
            checar(webhook.status_code == 200, f"POST /v1/me/webhook -> {webhook.status_code}")
            if webhook.json().get("segredo"):
                receptor.segredo = webhook.json()["segredo"].encode()

            passo("5. Emitir NFS-e")
            # Corpo guardado numa variável: o passo 6 precisa reenviar **exatamente** isto.
            corpo_nota = {
                "idempotency_key": "demo-e2e-001",
                "valor": "150.00",
                "descricao": "Corte + barba",
                "data_competencia": "2026-11-28",
                "tomador_nome": "Cliente Demo",
                "tomador_documento": "11144477735",
            }
            emissao = http.post("/v1/emissoes", headers=cabecalho, json=corpo_nota)
            checar(emissao.status_code == 201, f"POST /v1/emissoes -> {emissao.status_code}")
            if emissao.status_code != 201:
                print(emissao.text)
                return 1
            nota = emissao.json()
            checar(len(nota["chave"]) == 50, f"Chave de acesso: {nota['chave']}")

            passo("6. Idempotência (mesma chave de idempotência)")
            # Reenvio **idêntico** é o caso que o cliente faz: devolve a mesma nota.
            repetida = http.post("/v1/emissoes", headers=cabecalho, json=corpo_nota)
            checar(
                repetida.status_code == 200 and repetida.json()["ja_existia"] is True,
                f"reenvio idêntico -> {repetida.status_code} ja_existia={repetida.json().get('ja_existia')}",
            )
            checar(
                repetida.json()["invoice_id"] == nota["invoice_id"],
                "reenvio idêntico devolveu a MESMA fatura",
            )

            # Corpo diferente com a mesma chave é 409: sem isso, o cliente que pede R$ 100
            # recebia de volta a nota de R$ 50 e achava que emitiu o que pediu (auditoria §57).
            divergente = dict(corpo_nota, valor="999.00")
            conflito = http.post("/v1/emissoes", headers=cabecalho, json=divergente)
            checar(
                conflito.status_code == 409,
                f"corpo divergente com a mesma chave -> {conflito.status_code} (esperado 409)",
            )

            passo("7. DANFSe local (PDF)")
            danfse = http.get(f"/v1/emissoes/{nota['invoice_id']}/danfse", headers=cabecalho)
            checar(
                danfse.status_code == 200 and danfse.content.startswith(b"%PDF"),
                f"GET .../danfse -> {danfse.status_code}, {len(danfse.content)} bytes, PDF válido",
            )

            if URL_PUBLICA_DO_RECEPTOR:
                passo("8. Webhook assinado (aguardando o worker)")
                prazo = time.time() + 40
                while time.time() < prazo and not receptor.recebidos:
                    time.sleep(2)
                checar(bool(receptor.recebidos), f"webhook recebido: {len(receptor.recebidos)}")
                if receptor.recebidos:
                    primeiro = receptor.recebidos[0]
                    checar(
                        primeiro["assinatura_valida"],
                        f"assinatura HMAC válida: {primeiro['assinatura_valida']}",
                    )
                    checar(
                        primeiro["payload"].get("chave") == nota["chave"],
                        "payload corresponde à nota emitida",
                    )
            else:
                passo("8. Aviso da nota na fila (assinatura e corpo só com DEMO_WEBHOOK_URL)")
                fila = http.get("/v1/me/webhook/entregas", headers=cabecalho)
                entregas = fila.json() if fila.status_code == 200 else []
                checar(
                    [(e["tipo_evento"], e["url_destino"]) for e in entregas]
                    == [("nfse.autorizada", url_do_webhook)],
                    f"um aviso `nfse.autorizada` na fila de entregas ({len(entregas)} entrega)",
                )
        finally:
            if URL_PUBLICA_DO_RECEPTOR:
                receptor.parar()

        passo("9. Apuração da competência")
        apuracao = http.post(
            "/v1/apuracoes",
            headers=cabecalho,
            json={"competencia": "2026-11", "provedor": "man"},
        )
        checar(apuracao.status_code == 200, f"POST /v1/apuracoes -> {apuracao.status_code}")
        if apuracao.status_code == 200:
            dados_ap = apuracao.json()
            checar(
                dados_ap["quantidade_documentos"] >= 1,
                f"documentos na apuração: {dados_ap['quantidade_documentos']}, "
                f"ISS {dados_ap['total_iss']}",
            )

            passo("10. Guia (MAN/DNA)")
            guia = http.post(f"/v1/apuracoes/{dados_ap['id']}/guia", headers=cabecalho)
            checar(guia.status_code == 200, f"POST .../guia -> {guia.status_code}")
            if guia.status_code == 200:
                dados_guia = guia.json()
                checar(
                    dados_guia["numero"].startswith("DNA"),
                    f"guia {dados_guia['numero']} vencendo {dados_guia['vencimento']}",
                )

    print(f"\n{'=' * 60}")
    if sucessos == total:
        print(f"{VERDE}TODAS AS {total} VERIFICAÇÕES PASSARAM{ZERAR}")
        return 0
    print(f"{VERMELHO}{total - sucessos} de {total} verificações falharam{ZERAR}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
