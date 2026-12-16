"""Retentativa controlada: repete só o que é seguro repetir.

A decisão central, e o motivo do módulo existir: **autorização não se repete automaticamente**. Se a
resposta se perdeu, o documento pode ter sido autorizado — repetir cria duplicidade. Consulta é idempotente e
pode repetir.

Os testes cobrem o mecanismo e o contrato de uso:

- repete em erro transitório e devolve o resultado quando uma tentativa passa;
- esgota e levanta `RetentativasEsgotadas` com a causa preservada;
- erro definitivo (não transitório) **não** repete;
- o atraso cresce exponencialmente e para no teto;
- a rota de status repete (idempotente);
- a rota de emissão chama o autorizador **uma única vez**, mesmo com timeout — provar isso é provar que não
  há duplicidade por retry.
"""

from __future__ import annotations

import uuid

import pytest
from app.api.v1 import nfe_emissao
from app.core.cota_emissao import EmissaoCota
from app.nfe.retentativa import (
    RetentativasEsgotadas,
    atraso_s,
    com_retentativa,
)
from app.nfe.transporte import ErroTransporte

from tests.nfe_comum import retorno_stat

#: Cota folgada: este teste é sobre não repetir emissão, não sobre a cota.
COTA_SEM_LIMITE = EmissaoCota.padrao(limite=1000)


class ErroDefinitivo(Exception):
    """Rejeição fiscal: o serviço está no ar e respondeu. Repetir não muda nada."""


class TestMecanismo:
    async def test_sucesso_na_primeira_nao_espera(self) -> None:
        """Caminho comum: passou de primeira, nenhum sleep acontece."""
        chamadas = {"n": 0}

        async def acao() -> str:
            chamadas["n"] += 1
            return "ok"

        async def dormir(_segundos: float) -> None:
            raise AssertionError("não deveria esperar")

        assert await com_retentativa(acao, dormir=dormir) == "ok"
        assert chamadas["n"] == 1

    async def test_repete_e_devolve_quando_uma_tentativa_passa(self) -> None:
        chamadas = {"n": 0}
        esperas: list[float] = []

        async def acao() -> str:
            chamadas["n"] += 1
            if chamadas["n"] < 3:
                raise ErroTransporte("queda")
            return "ok"

        async def dormir(segundos: float) -> None:
            esperas.append(segundos)

        resultado = await com_retentativa(acao, tentativas=3, dormir=dormir)

        assert resultado == "ok"
        assert chamadas["n"] == 3
        assert esperas == [0.2, 0.4]

    async def test_esgota_e_preserva_a_causa(self) -> None:
        chamadas = {"n": 0}

        async def acao() -> str:
            chamadas["n"] += 1
            raise TimeoutError("sem resposta")

        async def dormir(_segundos: float) -> None:
            return None

        with pytest.raises(RetentativasEsgotadas) as erro:
            await com_retentativa(acao, tentativas=2, dormir=dormir)

        assert erro.value.tentativas == 2
        assert isinstance(erro.value.__cause__, TimeoutError)
        assert chamadas["n"] == 2

    async def test_erro_definitivo_nao_repete(self) -> None:
        chamadas = {"n": 0}

        async def acao() -> str:
            chamadas["n"] += 1
            raise ErroDefinitivo("rejeitada")

        async def dormir(_segundos: float) -> None:
            raise AssertionError("não deveria esperar")

        with pytest.raises(ErroDefinitivo):
            await com_retentativa(acao, tentativas=5, dormir=dormir)

        assert chamadas["n"] == 1

    async def test_tentativas_invalidas_recusam(self) -> None:
        async def acao() -> None:
            return None

        with pytest.raises(ValueError, match="tentativas"):
            await com_retentativa(acao, tentativas=0)


class TestAtraso:
    def test_cresce_e_para_no_teto(self) -> None:
        assert atraso_s(1) == 0.2
        assert atraso_s(2) == 0.4
        assert atraso_s(3) == 0.8
        assert atraso_s(10) == 2.0

    def test_tentativa_zero_recusa(self) -> None:
        with pytest.raises(ValueError, match="tentativa"):
            atraso_s(0)


class TestContratoDeUso:
    """A parte que importa: onde a retentativa pode e onde não pode ser usada."""

    @pytest.fixture(autouse=True)
    def registro_limpo(self):
        from app.core.metrics import registro as metricas
        from app.core.resiliencia import registro_padrao

        metricas.limpar()
        registro_padrao.resetar()
        yield
        metricas.limpar()
        registro_padrao.resetar()

    async def test_status_repete_ate_conseguir(self, cliente, app_teste, tenant_pronto) -> None:
        """Consulta de status é idempotente: repetir é seguro e o teste exige a repetição."""
        cabecalho = tenant_pronto["cabecalho"]
        chamadas = {"n": 0}

        class Instavel:
            async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
                chamadas["n"] += 1
                if chamadas["n"] < 3:
                    raise TimeoutError("queda")
                return retorno_stat("<cStat>107</cStat><xMotivo>Servico em operacao</xMotivo>")

        app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Instavel()
        try:
            resposta = await cliente.get("/v1/nfe/status?uf=GO", headers=cabecalho)
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["cstat"] == "107"
        assert chamadas["n"] == 3, "a consulta precisava ter repetido"

    async def test_emissao_nao_repete_nunca(self, monkeypatch) -> None:
        """O contrário do teste acima: autorização com resposta perdida NÃO pode ser reenviada sozinha.

        Chamado direto no handler, com sessão falsa: o que se prova é a contagem de chamadas ao serviço,
        não a infraestrutura HTTP — para isso já existem os testes da rota.
        """
        from app.api.v1 import nfe_emissao
        from app.core.catalogo_erros import CodigoErro, ErroDeCliente
        from app.nfe import servico as emissao

        from tests.test_nfe_emissao_servico import PEDIDO
        from tests.test_worker_lote import sem_encadear

        sem_encadear(monkeypatch)
        chamadas = {"n": 0}

        async def emitir_que_falha(*_args, **_kwargs):
            chamadas["n"] += 1
            raise ErroTransporte("resposta perdida")

        class SessaoFalsa:
            """Só o que o handler toca antes de chamar o serviço."""

            def __init__(self) -> None:
                self.add = lambda *_a, **_k: None
                self.commits = 0

            async def execute(self, *_a, **_k):
                """A trava de idempotência consulta `pg_try_advisory_xact_lock`; precisa devolver True.

                O objeto devolve os dois acessores porque `travar` usa `scalar_one_or_none` — dublê
                incompleto daria `AttributeError` e esconderia o que o teste quer provar.
                """

                class Resultado:
                    def scalar_one_or_none(self) -> bool:
                        return True

                    def scalar_one(self) -> bool:
                        return True

                return Resultado()

            async def scalar(self, *_a, **_k):
                return None

            async def flush(self) -> None:
                return None

            async def commit(self) -> None:
                self.commits += 1

            async def rollback(self) -> None:
                return None

        class TenantFalso:
            id = uuid.uuid4()
            api_key_prefix = "abcd1234"
            api_key_escopos = ("leitura", "emissao")

        class CertificadoFalso:
            # O certificado real sempre identifica CNPJ; o dublê também precisa, senão a
            # checagem de titularidade da rota barra antes do caminho de transporte.
            cnpj = "11222333000181"

        async def ativo(*_a, **_k):
            return CertificadoFalso()

        class CertificadoAberto:
            cnpj = "11222333000181"

        async def abrir(*_a, **_k):
            return CertificadoAberto()

        monkeypatch.setattr(nfe_emissao.certificados, "ativo", ativo)
        monkeypatch.setattr(nfe_emissao.certificados, "abrir_para_uso", abrir)
        monkeypatch.setattr(nfe_emissao, "_url_do_autorizador", lambda *_a, **_k: _url())
        monkeypatch.setattr(emissao, "emitir", emitir_que_falha)

        async def _url():
            return "https://homologacao.sefaz.invalida/nfe/ws"

        pedido = nfe_emissao.PedidoNfeIn.model_validate(PEDIDO)
        with pytest.raises(ErroDeCliente) as erro:
            await nfe_emissao.emitir_nfe(
                pedido=pedido,
                idempotency_key="retry-emissao-01",
                tenant=TenantFalso(),
                db=SessaoFalsa(),
                transporte=object(),
                cota=COTA_SEM_LIMITE,
            )

        assert erro.value.codigo is CodigoErro.AUTORIZADOR_INACESSIVEL
        assert chamadas["n"] == 1, (
            "emissão repetida automaticamente é duplicidade esperando acontecer"
        )
