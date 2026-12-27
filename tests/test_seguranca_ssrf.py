"""SSRF onde a URL vem do tenant (webhook) ou do pedido (CEP/CNPJ) — E9, classe 3.

Já provado em `test_webhook_destino.py`: esquema não-HTTP, `localhost`, sufixos internos e IP literal
canônico privado/loopback/link-local recusados; revalidação na entrega (`test_bordas_cobertura.py`).

Lacunas fechadas aqui, cada uma com o desvio que passava antes:

- IPv4 em forma numérica que o resolvedor aceita (`2130706433`, `127.1`, `0x7f.0.0.1`, `0177.0.0.1`)
  era tratado como **nome DNS** e liberado; a conexão ia para `127.0.0.1`;
- faixas que não são "privadas" mas também não são globais (CGNAT `100.64/10`, onde há metadata de
  nuvem) e IPv6 com IPv4 embutido;
- nome DNS que **resolve** para endereço interno (DNS curinga, rebinding simples) — na configuração e
  na entrega;
- `webhook_url` na criação do tenant só olhava o esquema;
- redirecionamento do destino para a rede interna não é seguido.

CEP e CNPJ: o identificador do pedido entra no caminho da URL do provedor; prova-se que só sobra
alfanumérico (sem `/`, `?`, `#`, `..`), e o host é sempre o fixo do código.
"""

from __future__ import annotations

import re
from typing import Any

import httpx
import pytest
from app.webhooks import service as webhook_service
from app.webhooks.service import ErroWebhook, validar_destino, validar_destino_resolvido

INTERNOS_NUMERICOS = [
    "http://2130706433/hook",  # 127.0.0.1 como inteiro
    "http://127.1/hook",
    "http://0x7f.0.0.1/hook",
    "http://0177.0.0.1/hook",
    "http://0x7f000001/hook",
    "http://169.254.43518/latest/meta-data/",  # 169.254.169.254 em duas partes
    "http://0/hook",
    "http://100.100.100.200/latest/meta-data/",  # metadata em CGNAT
    "http://[::ffff:127.0.0.1]/hook",
    "http://[::ffff:a9fe:a9fe]/hook",  # ::ffff:169.254.169.254
    "http://[fd00::1]/hook",
    "http://localhost./hook",  # ponto final de FQDN
]


def _resolvedor(mapa: dict[str, list[str]]):
    async def resolver(host: str) -> list[str]:
        return mapa.get(host, [])

    return resolver


class TestLiteral:
    @pytest.mark.parametrize("url", INTERNOS_NUMERICOS)
    def test_forma_numerica_interna_e_recusada(self, url: str) -> None:
        with pytest.raises(ErroWebhook):
            validar_destino(url)

    @pytest.mark.parametrize(
        "url",
        [
            "https://8.8.8.8/hook",
            "https://134744072/hook",  # 8.8.8.8 como inteiro: global, passa
            "https://1.2.3.4.5/hook",  # cinco partes não é IPv4: é nome
            "https://08.1.1.1/hook",  # octal inválido não é IPv4: é nome
            "https://0xg.1.1.1/hook",
            "https://999.1.1.1/hook",
            "https://1.16777216/hook",  # última parte grande demais para duas partes
        ],
    )
    def test_forma_que_nao_e_interna_passa(self, url: str) -> None:
        assert validar_destino(url) == url

    @pytest.mark.parametrize(
        "url", ["gopher://x.com/_", "dict://x.com:11211/", "file:///etc/passwd", "ftp://x.com/"]
    )
    def test_esquema_nao_http_e_recusado(self, url: str) -> None:
        with pytest.raises(ErroWebhook, match="http"):
            validar_destino(url)


class TestIpv6ComDestinoInterno:
    """IPv6 que leva a um IPv4 interno, ou que só existe dentro de uma rede. `is_global` sozinho aceita estes."""

    @pytest.mark.parametrize(
        "endereco",
        [
            "64:ff9b::7f00:1",  # NAT64 de 127.0.0.1
            "64:ff9b::a9fe:a9fe",  # NAT64 de 169.254.169.254
            "2002:7f00:1::",  # 6to4 de 127.0.0.1
            "2002:a00:5::1",  # 6to4 de 10.0.0.5
            "::127.0.0.1",
            "::ffff:0:10.0.0.5",
            "64:ff9b:1::a00:5",
            "fec0::1",
            "5f00::1",  # SRv6: existe só dentro da rede de quem o usa
        ],
    )
    async def test_recusado_na_url_e_na_resolucao(self, endereco: str, monkeypatch) -> None:
        with pytest.raises(ErroWebhook, match="interno"):
            validar_destino(f"https://[{endereco}]/hook")
        monkeypatch.setattr(
            webhook_service, "resolver_nome", _resolvedor({"v6.cliente.com": [endereco]})
        )
        with pytest.raises(ErroWebhook, match="resolvido de"):
            await validar_destino_resolvido("https://v6.cliente.com/hook")

    @pytest.mark.parametrize("endereco", ["2606:4700::1111", "64:ff9b::808:808"])
    def test_publico_passa(self, endereco: str) -> None:
        url = f"https://[{endereco}]/hook"
        assert validar_destino(url) == url


class TestResolucao:
    async def test_nome_que_resolve_para_interno_e_recusado(self, monkeypatch) -> None:
        monkeypatch.setattr(
            webhook_service,
            "resolver_nome",
            _resolvedor(
                {"127.0.0.1.nip.io": ["127.0.0.1"], "metadata.cliente.com": ["169.254.169.254"]}
            ),
        )
        for url in ("https://127.0.0.1.nip.io/hook", "https://metadata.cliente.com/x"):
            with pytest.raises(ErroWebhook, match="resolvido de"):
                await validar_destino_resolvido(url)

    async def test_basta_um_endereco_interno_entre_varios(self, monkeypatch) -> None:
        monkeypatch.setattr(
            webhook_service,
            "resolver_nome",
            _resolvedor({"misto.cliente.com": ["93.184.216.34", "10.0.0.5"]}),
        )
        with pytest.raises(ErroWebhook, match=r"10\.0\.0\.5"):
            await validar_destino_resolvido("https://misto.cliente.com/hook")

    async def test_nome_publico_passa(self, monkeypatch) -> None:
        monkeypatch.setattr(
            webhook_service, "resolver_nome", _resolvedor({"api.cliente.com": ["93.184.216.34"]})
        )
        url = "https://api.cliente.com/hook"
        assert await validar_destino_resolvido(url) == url

    async def test_ip_literal_nao_consulta_dns(self, monkeypatch) -> None:
        async def proibido(host: str) -> list[str]:  # pragma: no cover - chamar é a falha
            raise AssertionError("IP literal não precisa de DNS")

        monkeypatch.setattr(webhook_service, "resolver_nome", proibido)
        assert await validar_destino_resolvido("https://8.8.8.8/hook") == "https://8.8.8.8/hook"

    async def test_resolvedor_real_le_o_sistema_e_nao_explode(self) -> None:
        """O resolvedor de produção: `localhost` sai do arquivo de hosts; rótulo inválido vira vazio."""
        assert "127.0.0.1" in await webhook_service._resolver_dns("localhost") or (
            "::1" in await webhook_service._resolver_dns("localhost")
        )
        assert await webhook_service._resolver_dns("x" * 64 + ".invalid") == []


class TestConfiguracaoPelaApi:
    async def test_webhook_para_nome_que_resolve_interno_e_recusado(
        self, cliente, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            webhook_service, "resolver_nome", _resolvedor({"hook.atacante.com": ["10.1.2.3"]})
        )
        tenant = (
            await cliente.post("/v1/tenants", json={"slug": "ssrf-a", "nome": "SSRF A LTDA"})
        ).json()

        resposta = await cliente.post(
            "/v1/me/webhook",
            json={"url": "https://hook.atacante.com/x", "rotacionar_segredo": True},
            headers={"X-API-Key": tenant["api_key"]},
        )

        assert resposta.status_code == 422, resposta.text

    @pytest.mark.parametrize(
        "url", ["http://169.254.169.254/latest/meta-data/", "http://2130706433/", "http://[::1]/"]
    )
    async def test_criacao_de_tenant_recusa_webhook_interno(self, cliente, url: str) -> None:
        resposta = await cliente.post(
            "/v1/tenants",
            json={"slug": "ssrf-criacao", "nome": "SSRF Criacao LTDA", "webhook_url": url},
        )

        assert resposta.status_code == 422, resposta.text
        assert "interno" in resposta.text

    @pytest.mark.parametrize("url", [None, ""])
    async def test_criacao_sem_webhook_continua_aceita(self, cliente, url) -> None:
        """Contraprova: a regra nova não pode tornar o webhook obrigatório na criação."""
        resposta = await cliente.post(
            "/v1/tenants",
            json={"slug": "ssrf-sem-hook", "nome": "Sem Hook LTDA", "webhook_url": url},
        )

        assert resposta.status_code == 201, resposta.text


class TestEntrega:
    async def _entrega(self, cliente, sessao_db, url_destino: str):
        from app.db.models.ops import StatusWebhook, WebhookDelivery
        from app.db.models.tenant import Tenant
        from sqlalchemy import select

        criado = await cliente.post(
            "/v1/tenants", json={"slug": "ssrf-entrega", "nome": "SSRF Entrega LTDA"}
        )
        configurado = await cliente.post(
            "/v1/me/webhook",
            json={"url": "https://destino.invalid/hook"},
            headers={"X-API-Key": criado.json()["api_key"]},
        )
        assert configurado.status_code == 200, configurado.text
        tenant_db = (
            await sessao_db.execute(select(Tenant).where(Tenant.slug == "ssrf-entrega"))
        ).scalar_one()
        entrega = WebhookDelivery(
            tenant_id=tenant_db.id,
            tipo_evento="nfse.autorizada",
            url_destino=url_destino,
            payload={"chave": "x" * 44},
            status=StatusWebhook.PENDENTE,
        )
        sessao_db.add(entrega)
        await sessao_db.commit()
        return entrega

    async def test_nome_que_passou_a_resolver_interno_nao_e_entregue(
        self, cliente, sessao_db, monkeypatch
    ) -> None:
        """Rebinding entre configuração e entrega: a entrega resolve de novo e recusa."""
        from app.db.models.ops import StatusWebhook

        entrega = await self._entrega(cliente, sessao_db, "https://rebind.atacante.com/hook")
        monkeypatch.setattr(
            webhook_service, "resolver_nome", _resolvedor({"rebind.atacante.com": ["127.0.0.1"]})
        )
        pedidos: list[httpx.Request] = []

        def handler(pedido: httpx.Request) -> httpx.Response:  # pragma: no cover - não pode rodar
            pedidos.append(pedido)
            return httpx.Response(200)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            await webhook_service.entregar(sessao_db, entrega, cliente=http)

        assert pedidos == [], "payload assinado saiu para endereço interno"
        assert entrega.status is StatusWebhook.FALHOU
        assert "interno" in (entrega.ultimo_erro or "")

    async def test_redirect_para_metadata_nao_e_seguido(
        self, cliente, sessao_db, monkeypatch
    ) -> None:
        """O cliente **padrão** da entrega (não um injetado pelo teste) não segue 3xx."""
        from app.db.models.ops import StatusWebhook

        entrega = await self._entrega(cliente, sessao_db, "https://destino.invalid/hook")
        pedidos: list[str] = []

        def handler(pedido: httpx.Request) -> httpx.Response:
            pedidos.append(str(pedido.url))
            return httpx.Response(
                302, headers={"Location": "http://169.254.169.254/latest/meta-data/iam/"}
            )

        cliente_real = httpx.AsyncClient

        def cliente_com_dublê(**kwargs: Any) -> httpx.AsyncClient:
            # Mantém os argumentos do código (inclusive `follow_redirects`); só troca o transporte.
            return cliente_real(**{**kwargs, "transport": httpx.MockTransport(handler)})

        monkeypatch.setattr(webhook_service.httpx, "AsyncClient", cliente_com_dublê)

        await webhook_service.entregar(sessao_db, entrega)

        assert pedidos == ["https://destino.invalid/hook"], pedidos
        assert entrega.codigo_http == 302
        assert entrega.status is StatusWebhook.FALHOU


class TestIdentificadorNaUrlDoProvedor:
    @pytest.mark.parametrize(
        ("entrada", "vira_cep_valido"),
        [
            ("01001-000/../../admin", True),
            ("01001000#@evil.com", True),
            ("01001000?redirect=http://169.254.169.254", False),
            ("..%2F..%2F01001000", False),
        ],
    )
    async def test_cep_so_leva_digitos_para_o_provedor(
        self, entrada: str, vira_cep_valido: bool
    ) -> None:
        from app.cep.client import CepInvalido, FonteIndisponivel, consultar

        vistos: list[httpx.URL] = []

        def handler(pedido: httpx.Request) -> httpx.Response:
            vistos.append(pedido.url)
            return httpx.Response(404)

        esperado = FonteIndisponivel if vira_cep_valido else CepInvalido
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(esperado):
                await consultar(entrada, cliente=http)

        assert len(vistos) == (2 if vira_cep_valido else 0)
        for url in vistos:
            assert url.host in {"viacep.com.br", "brasilapi.com.br"}
            assert re.fullmatch(r"/(ws/\d{8}/json/|api/cep/v2/\d{8})", url.path), url
            assert not url.query and not url.fragment

    @pytest.mark.parametrize(
        "entrada", ["../../admin", "11.222.333/0001-81/../x", "11222333000181?x=1", "a/b"]
    )
    def test_cnpj_normalizado_nao_carrega_separador_de_caminho(self, entrada: str) -> None:
        from app.cnpj.client import CnpjInvalido, validar_entrada

        from notasbr.cadastros import normalizar_cnpj

        assert re.fullmatch(r"[0-9A-Z]*", normalizar_cnpj(entrada))
        try:
            normalizado = validar_entrada(entrada)
        except CnpjInvalido:
            return
        assert re.fullmatch(r"[0-9A-Z]{14}", normalizado)
