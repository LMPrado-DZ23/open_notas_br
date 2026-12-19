"""Ramos de plataforma: reaproveitamento de engine, boot em produção com token, DLQ sem filtro,
cliente HTTP sem certificado e resposta ABRASF sem namespace.

São contratos de infraestrutura e de interpretação de resposta — o que quebra a emissão
inteira quando muda, e por isso não pode ficar sem teste:

- engine e sessionmaker do processo são criados **uma vez**; a segunda chamada devolve o
  mesmo objeto (recriar engine a cada chamada abre pool novo e vaza conexão);
- produção com `ADMIN_API_TOKEN` configurado não emite o aviso de token ausente;
- `listar(status=None)` na DLQ devolve itens de qualquer status (é o que a tela de
  auditoria usa para ver o que já foi reprocessado);
- sem certificado, o cliente HTTP não injeta `verify` (mTLS é do certificado, não do
  cliente genérico);
- resposta ABRASF sem namespace no corpo é interpretada: há provedor que não declara
  namespace e a resposta não pode virar "sem Body SOAP".
"""

from __future__ import annotations

import base64
import logging

import httpx
from app.db import session as db_session
from app.main import lifespan
from app.nfse.drivers_abrasf import interpretar
from app.nfse.transport import criar_cliente
from app.worker import dlq as dlq_service
from app.worker.dlq import QUALQUER_CONSUMIDOR, listar
from fastapi import FastAPI

from tests.test_dlq import criar_tenant
from tests.test_nfse_drivers_abrasf import resposta


class TestEngineReaproveitado:
    def test_engine_existente_nao_e_recriado(self, monkeypatch) -> None:
        """Com engine já criada, `obter_engine` devolve a mesma instância."""
        marcador = object()
        monkeypatch.setattr(db_session, "_engine", marcador)

        assert db_session.obter_engine() is marcador

    def test_sessionmaker_do_worker_existente_nao_e_recriado(self, monkeypatch) -> None:
        """Com o sessionmaker do worker já criado, a segunda chamada devolve o mesmo objeto —
        recriar aqui perderia o `statement_timeout` longo dos lotes."""
        marcador = object()
        monkeypatch.setattr(db_session, "_worker_sessionmaker", marcador)

        assert db_session.obter_sessionmaker_worker() is marcador


class TestBootProducaoComToken:
    async def test_com_admin_token_nao_avisa_ausencia(self, monkeypatch, caplog) -> None:
        """Produção **com** `ADMIN_API_TOKEN` não emite `admin_api_token_ausente`, e o
        desligamento continua fechando engine e Redis na ordem."""
        from app.core.config import Settings

        conf = Settings(
            environment="production",
            nfse_adapter="mock",
            admin_api_token="token-configurado",
            master_encryption_key=base64.b64encode(b"k" * 32).decode(),
        )
        verificacoes: list[Settings] = []
        monkeypatch.setattr("app.main.get_settings", lambda: conf)
        monkeypatch.setattr("app.main._verificar_integridade_dos_schemas", verificacoes.append)
        monkeypatch.setattr("app.main.configurar_logging", lambda *a, **k: None)

        fechados: list[str] = []

        async def dispose() -> None:
            fechados.append("engine")

        async def fecha_redis() -> None:
            fechados.append("redis")

        monkeypatch.setattr("app.main.dispose_engine", dispose)
        monkeypatch.setattr("app.main.fechar_redis", fecha_redis)

        with caplog.at_level(logging.WARNING):
            async with lifespan(FastAPI()):
                pass

        assert "admin_api_token_ausente" not in caplog.text
        assert verificacoes == [conf], "a verificação dos XSD continua rodando no boot"
        assert fechados == ["engine", "redis"]


class TestListagemDlq:
    async def test_status_none_lista_itens_de_qualquer_status(self, sessao_db) -> None:
        """Item já reprocessado não aparece na listagem padrão (pendentes) e aparece quando o
        chamador pede `status=None` — é como a auditoria vê o histórico."""
        tenant = await criar_tenant(sessao_db, "r-1")
        item = await dlq_service.enfileirar(
            sessao_db, tenant_id=tenant.id, fila="emissao", payload={"n": 1}
        )
        await sessao_db.commit()
        await dlq_service.preparar_replay(
            sessao_db, tenant_id=tenant.id, item_id=item.id, consumidor_id=QUALQUER_CONSUMIDOR
        )
        await sessao_db.commit()

        assert await listar(sessao_db, tenant_id=tenant.id, consumidor_id=QUALQUER_CONSUMIDOR) == []
        todos = await listar(
            sessao_db, tenant_id=tenant.id, status=None, consumidor_id=QUALQUER_CONSUMIDOR
        )

        assert [registro.id for registro in todos] == [item.id]
        assert todos[0].status.value == "reprocessado"


class TestClienteHttp:
    def test_sem_certificado_nao_injeta_verify(
        self, monkeypatch, cliente_real_com_rede_trocada
    ) -> None:
        """Sem certificado e sem transport, o cliente sai com a verificação padrão do httpx:
        `verify` não é passado para o construtor."""
        capturado: dict[str, object] = {}

        class ClienteFalso:
            def __init__(self, **kwargs: object) -> None:
                capturado.update(kwargs)

        monkeypatch.setattr(httpx, "Client", ClienteFalso)

        criar_cliente()

        assert "verify" not in capturado
        assert capturado["follow_redirects"] is False

    def test_com_certificado_injeta_o_contexto_tls(
        self, monkeypatch, cliente_real_com_rede_trocada
    ) -> None:
        """Controle: com certificado, o contexto TLS dele é o `verify` do cliente."""

        class ClienteFalso:
            def __init__(self, **kwargs: object) -> None:
                self.kwargs = kwargs

        contexto = object()

        class CertificadoFalso:
            def ssl_context(self) -> object:
                return contexto

        monkeypatch.setattr(httpx, "Client", ClienteFalso)

        cliente = criar_cliente(CertificadoFalso())  # type: ignore[arg-type]

        assert cliente.kwargs["verify"] is contexto


class TestRespostaAbrasfSemNamespace:
    def test_corpo_sem_namespace_e_interpretado(self) -> None:
        """Provedor que devolve o corpo sem `xmlns` continua sendo lido: código e mensagem são
        encontrados, e o código 2 é sucesso."""
        corpo = (
            "<EnviarLoteRpsResposta><ListaMensagemRetorno><MensagemRetorno>"
            "<Codigo>2</Codigo><Mensagem>lote recebido</Mensagem>"
            "</MensagemRetorno></ListaMensagemRetorno>"
            "<Protocolo>PROT-9</Protocolo></EnviarLoteRpsResposta>"
        )

        resultado = interpretar(resposta(corpo))

        assert resultado.sucesso is True
        assert resultado.codigo == "2"
        assert resultado.mensagem == "lote recebido"
        assert resultado.protocolo == "PROT-9"
