"""Registro de evento genérico da NFS-e — o catálogo decide, o serviço recusa o resto.

Duas guardas que evitam chamada inútil e erro genérico da SEFIN:

1. **cancelamento não passa por aqui** — tem rota própria porque muda status e valida motivo;
2. **evento de ofício não é do contribuinte** — quem dispara é o fisco.

Nenhum certificado real e nenhuma chamada de rede: o adaptador é dublê.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from app.db.models.enums import AmbienteFiscal, StatusFatura
from app.db.models.invoice import Invoice
from app.nfse import eventos as servico
from app.nfse.adapter import RespostaEvento
from app.nfse.errors import ErroSefin, TipoErroFiscal
from app.nfse.eventos_tipos import ErroDeEventoCatalogo

from tests.apoio_evento_nfse import evento_xml

TENANT = SimpleNamespace(id=uuid.uuid4())
#: O adaptador real configurado (caminho de produção): o cliente é o `ClienteFalso` trocado na fábrica.
CONF = SimpleNamespace(
    sefin_base_url="", sefin_permitir_host_nao_oficial=False, nfse_adapter="sefin"
)
CODIGO_CONTRIBUINTE = "202201"
CODIGO_OFICIO = "101103"


class ResultadoFalso:
    def __init__(self, item=None, escalar: int = 0) -> None:
        self._item = item
        self._escalar = escalar

    def scalars(self) -> ResultadoFalso:
        return self

    def first(self):
        return self._item

    def scalar_one(self) -> int:
        return self._escalar


class SessaoFila:
    def __init__(self, *resultados) -> None:
        self._fila = list(resultados)
        self.adicionados: list = []
        self.flushes = 0

    def add(self, objeto: object) -> None:
        self.adicionados.append(objeto)

    async def flush(self) -> None:
        self.flushes += 1

    async def commit(self) -> None:
        """O uso do certificado é confirmado antes de a SEFIN ser chamada."""

    async def execute(self, consulta: object) -> ResultadoFalso:
        return self._fila.pop(0) if self._fila else ResultadoFalso()


def _invoice() -> Invoice:
    return Invoice(
        id=uuid.uuid4(),
        tenant_id=TENANT.id,
        idempotency_key="k1",
        status=StatusFatura.AUTORIZADA,
        valor_servico="10.00",
        descricao_servico="servico",
        competencia="2026-11",
    )


def _documento(ambiente: str = "homologacao") -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        chave="5200258" + "1" * 43,
        ambiente=AmbienteFiscal(ambiente),
        # Nota do Emissor Nacional: sem a marca da rota municipal ABRASF.
        resposta_bruta=None,
        # Sem XML gravado a versão do leiaute é a 1.01 (ADR 0017).
        xml_autorizado=None,
        xml_assinado=None,
    )


class TestValidarTipo:
    def test_cancelamento_e_reservado(self) -> None:
        with pytest.raises(servico.TipoReservado) as erro:
            servico.validar_tipo(servico.CANCELAMENTO)

        assert "rota própria" in str(erro.value)

    def test_codigo_inexistente_recusa(self) -> None:
        with pytest.raises(ErroDeEventoCatalogo):
            servico.validar_tipo("999999")

    def test_evento_de_oficio_recusa_por_padrao(self) -> None:
        with pytest.raises(servico.EventoNaoAplicavel) as erro:
            servico.validar_tipo(CODIGO_OFICIO)

        assert "de ofício" in str(erro.value)

    def test_evento_de_oficio_aceito_com_permissao(self) -> None:
        servico.validar_tipo(CODIGO_OFICIO, permitir_oficio=True)

    def test_evento_do_contribuinte_passa(self) -> None:
        servico.validar_tipo(CODIGO_CONTRIBUINTE)

    def test_cancelamento_por_substituicao_e_do_sistema_nacional(self) -> None:
        # Anexo II v1.02, aba "TIPO EVENTOS DE NFSe": o autor do 105102 é o município emissor ("MEmis").
        with pytest.raises(servico.TipoReservado, match="substituicao"):
            servico.validar_tipo("105102", permitir_oficio=True)
        assert "105102" not in servico.tipos_disponiveis(incluir_oficio=True)


class TestDocumento:
    async def test_sem_documento_recusa(self) -> None:
        with pytest.raises(servico.ErroDeEvento) as erro:
            await servico._documento_autorizado(SessaoFila(), TENANT.id, _invoice())

        assert "não há nota" in str(erro.value)


def _grupo(*_a, campos: dict[str, str], **_k) -> bytes:
    """No lugar do pedido, só os campos: a SEFIN falsa os devolve dentro do evento."""
    return "".join(f"<{nome}>{valor}</{nome}>" for nome, valor in campos.items()).encode()


def _preparar(monkeypatch, *, certificado=None, erro=None):
    monkeypatch.setattr(servico.certificados, "ativo", lambda *a: _async(SimpleNamespace(id="c")))
    monkeypatch.setattr(
        servico.certificados,
        "abrir_para_uso",
        lambda *a, **k: _async(certificado or SimpleNamespace(cnpj="64339333000122")),
    )
    monkeypatch.setattr(servico, "construir_evento", _grupo)
    # O pedido é só os campos; o XSD tem prova própria em `tests/test_contrato_v2_nfse.py`.
    monkeypatch.setattr(servico, "conferir_no_xsd", lambda *_a: None)
    monkeypatch.setattr(servico, "assinar_pedido_evento", lambda xml, cert: xml)

    # A gravação antes da rede, a sequência e a releitura travada são provadas com PostgreSQL em
    # `tests/test_nfse_eventos_rede_livre.py`; aqui a sessão é falsa e o pedido é sempre desta requisição.
    guardadas: list = []

    async def iniciar(_sessao, _tenant, invoice, **_k):
        guardadas.append(invoice)
        return servico.evento_em_voo.EmVoo(uuid.uuid4(), consultar_antes=False, sequencia=3)

    async def depois_da_rede(*_a, **_k):
        return guardadas[-1], True

    async def registrada(*_a, **_k):
        return None

    monkeypatch.setattr(servico.evento_em_voo, "iniciar", iniciar)
    monkeypatch.setattr(servico.evento_em_voo, "depois_da_rede", depois_da_rede)
    monkeypatch.setattr(servico.evento_em_voo, "registrada", registrada)

    class AdapterFalso:
        def __init__(self) -> None:
            self.chamadas: list = []

        def registrar_evento(self, chave, xml, operacao=""):
            self.chamadas.append(operacao)
            if erro is not None:
                raise erro
            return RespostaEvento(
                evento_xml=evento_xml(chave, CODIGO_CONTRIBUINTE, 3, grupo=xml.decode()),
                data_processamento="2026-11-28",
            )

        def fechar(self) -> None:
            return None

    return AdapterFalso()


class TestRegistrar:
    async def test_sem_certificado_ativo_recusa(self, monkeypatch) -> None:
        monkeypatch.setattr(servico.certificados, "ativo", lambda *a: _async(None))

        with pytest.raises(servico.ErroDeEvento) as erro:
            await servico.registrar(
                SessaoFila(ResultadoFalso(_documento())),
                TENANT,
                _invoice(),
                codigo=CODIGO_CONTRIBUINTE,
                campos={},
                settings=CONF,
            )

        assert "certificado A1 ativo" in str(erro.value)

    async def test_certificado_sem_cnpj_recusa(self, monkeypatch) -> None:
        monkeypatch.setattr(
            servico.certificados, "ativo", lambda *a: _async(SimpleNamespace(id="c"))
        )
        monkeypatch.setattr(
            servico.certificados,
            "abrir_para_uso",
            lambda *a, **k: _async(SimpleNamespace(cnpj=None)),
        )

        with pytest.raises(servico.ErroDeEvento) as erro:
            await servico.registrar(
                SessaoFila(ResultadoFalso(_documento())),
                TENANT,
                _invoice(),
                codigo=CODIGO_CONTRIBUINTE,
                campos={},
                settings=CONF,
            )

        assert "não identifica CNPJ" in str(erro.value)

    async def test_erro_de_payload_sobe_sem_virar_conflito(self, monkeypatch) -> None:
        monkeypatch.setattr(
            servico.certificados, "ativo", lambda *a: _async(SimpleNamespace(id="c"))
        )
        monkeypatch.setattr(
            servico.certificados,
            "abrir_para_uso",
            lambda *a, **k: _async(SimpleNamespace(cnpj="64339333000122")),
        )

        def construir(*a, **k):
            raise ErroDeEventoCatalogo("campo obrigatório ausente")

        monkeypatch.setattr(servico, "construir_evento", construir)

        with pytest.raises(ErroDeEventoCatalogo):
            await servico.registrar(
                SessaoFila(ResultadoFalso(_documento())),
                TENANT,
                _invoice(),
                codigo=CODIGO_CONTRIBUINTE,
                campos={},
                settings=CONF,
            )

    async def test_sucesso_registra_com_sequencia(self, monkeypatch) -> None:
        adapter = _preparar(monkeypatch)
        sessao = SessaoFila(ResultadoFalso(_documento()))
        invoice = _invoice()

        resposta = await servico.registrar(
            sessao,
            TENANT,
            invoice,
            codigo=CODIGO_CONTRIBUINTE,
            campos={"xCampo": "1"},
            adapter=adapter,
            settings=CONF,
        )

        assert resposta.data_processamento
        eventos = [e for e in sessao.adicionados if e.tipo == f"evento_{CODIGO_CONTRIBUINTE}"]
        assert eventos and eventos[0].sequencia == 3, "a sequência é a reservada antes do envio"
        assert adapter.chamadas == [f"evento {CODIGO_CONTRIBUINTE}"]

    async def test_falha_da_sefin_preserva_trilha(self, monkeypatch) -> None:
        erro = ErroSefin(tipo=TipoErroFiscal.INDISPONIVEL, resumo="recusado", http_status=429)
        adapter = _preparar(monkeypatch, erro=erro)
        sessao = SessaoFila(ResultadoFalso(_documento()))

        with pytest.raises(ErroSefin):
            await servico.registrar(
                sessao,
                TENANT,
                _invoice(),
                codigo=CODIGO_CONTRIBUINTE,
                campos={},
                adapter=adapter,
                settings=CONF,
            )

        falhas = [e for e in sessao.adicionados if e.tipo == f"evento_{CODIGO_CONTRIBUINTE}_falhou"]
        assert falhas and falhas[0].status == "falhou"

    async def test_evento_de_outra_nota_nao_e_gravado(self, monkeypatch) -> None:
        """A SEFIN devolve o evento de outra nota: fica a falha ambígua na trilha, nunca o registro."""
        adapter = _preparar(monkeypatch)
        adapter.registrar_evento = lambda *_a, **_k: RespostaEvento(
            evento_xml=evento_xml("9" * 50, CODIGO_CONTRIBUINTE, 3)
        )
        adapter.consultar_evento = lambda *_a, **_k: None
        sessao = SessaoFila(ResultadoFalso(_documento()))

        with pytest.raises(ErroSefin) as erro:
            await servico.registrar(
                sessao,
                TENANT,
                _invoice(),
                codigo=CODIGO_CONTRIBUINTE,
                campos={},
                adapter=adapter,
                settings=CONF,
            )

        assert erro.value.tipo is TipoErroFiscal.AMBIGUO
        assert [e.tipo for e in sessao.adicionados] == [f"evento_{CODIGO_CONTRIBUINTE}_falhou"]

    async def test_sem_adapter_monta_e_fecha_cliente(self, monkeypatch) -> None:
        _preparar(monkeypatch)
        fechados: list[bool] = []

        class ClienteFalso:
            def __init__(self, *a, **k) -> None:
                pass

            def registrar_evento(self, chave, xml, operacao=""):
                return RespostaEvento(
                    evento_xml=evento_xml(chave, CODIGO_CONTRIBUINTE, 3, grupo=xml.decode()),
                    data_processamento="2026-11-28",
                )

            def fechar(self) -> None:
                fechados.append(True)

        monkeypatch.setattr("app.nfse.factory.SefinNacionalClient", ClienteFalso)

        await servico.registrar(
            SessaoFila(ResultadoFalso(_documento())),
            TENANT,
            _invoice(),
            codigo=CODIGO_CONTRIBUINTE,
            campos={},
            settings=CONF,
        )

        assert fechados == [True]


class TestTiposDisponiveis:
    def test_exclui_cancelamento(self) -> None:
        assert servico.CANCELAMENTO not in servico.tipos_disponiveis()

    def test_inclui_oficio_quando_pedido(self) -> None:
        com_oficio = servico.tipos_disponiveis(incluir_oficio=True)
        sem_oficio = servico.tipos_disponiveis()

        assert len(com_oficio) >= len(sem_oficio)
        assert CODIGO_OFICIO in com_oficio and CODIGO_OFICIO not in sem_oficio


async def _async(valor):
    return valor
