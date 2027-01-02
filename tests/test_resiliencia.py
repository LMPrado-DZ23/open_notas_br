"""Registro de circuitos e execução protegida."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.consumidores import contexto
from app.core.circuit import CircuitoAberto, Estado, FalhaDaEmpresa
from app.core.resiliencia import responsaveis
from app.db.models.consumidor import CONSUMIDOR_PADRAO_ID
from app.nfse.resiliencia import (
    RegistroCircuitos,
    chave_municipio,
    chave_sefaz,
    executar,
)


def registro(limite: int = 3) -> RegistroCircuitos:
    return RegistroCircuitos(limite_falhas=limite, espera_s=30.0)


async def falha_transitoria() -> str:
    raise ConnectionError("SEFAZ fora do ar")


async def rejeicao_fiscal() -> str:
    raise ValueError("rejeição 539")


class TestExecucao:
    async def test_sucesso_passa_e_fecha(self) -> None:
        r = registro()

        async def ok() -> str:
            return "autorizada"

        assert (
            await executar(r, chave_sefaz("GO", "autorizacao", ambiente="2", modelo="55"), ok)
            == "autorizada"
        )
        assert (
            r.obter(chave_sefaz("GO", "autorizacao", ambiente="2", modelo="55")).estado
            is Estado.FECHADO
        )

    async def test_falha_transitoria_propaga(self) -> None:
        r = registro()
        with pytest.raises(ConnectionError):
            await executar(
                r, chave_sefaz("GO", "autorizacao", ambiente="2", modelo="55"), falha_transitoria
            )

    async def test_abre_apos_o_limite(self) -> None:
        r = registro(limite=2)
        chave = chave_sefaz("GO", "autorizacao", ambiente="2", modelo="55")
        for _ in range(2):
            with pytest.raises(ConnectionError):
                await executar(r, chave, falha_transitoria)
        assert r.obter(chave).estado is Estado.ABERTO

    async def test_aberto_nao_chama_o_servico(self) -> None:
        r = registro(limite=1)
        chave = chave_sefaz("GO", "autorizacao", ambiente="2", modelo="55")
        with pytest.raises(ConnectionError):
            await executar(r, chave, falha_transitoria)

        chamou = False

        async def nao_devia() -> str:
            nonlocal chamou
            chamou = True
            return "x"

        # Circuito aberto levanta SEM executar: é o ponto de existir o circuito.
        with pytest.raises(CircuitoAberto):
            await executar(r, chave, nao_devia)
        assert chamou is False

    async def test_rejeicao_fiscal_nao_abre(self) -> None:
        r = registro(limite=1)
        chave = chave_sefaz("GO", "autorizacao", ambiente="2", modelo="55")
        for _ in range(3):
            with pytest.raises(ValueError):
                await executar(r, chave, rejeicao_fiscal)
        # Serviço no ar e respondendo: abrir por erro nosso pararia de emitir.
        assert r.obter(chave).estado is Estado.FECHADO

    async def test_timeout_e_transitorio(self) -> None:
        r = registro(limite=1)

        async def estoura() -> str:
            raise TimeoutError

        with pytest.raises(asyncio.TimeoutError):
            await executar(r, chave_sefaz("GO", "status", ambiente="2", modelo="55"), estoura)
        assert (
            r.obter(chave_sefaz("GO", "status", ambiente="2", modelo="55")).estado is Estado.ABERTO
        )


class TestIsolamento:
    async def test_ufs_diferentes_nao_se_afetam(self) -> None:
        r = registro(limite=1)
        go = chave_sefaz("GO", "autorizacao", ambiente="2", modelo="55")
        sp = chave_sefaz("SP", "autorizacao", ambiente="2", modelo="55")

        with pytest.raises(ConnectionError):
            await executar(r, go, falha_transitoria)
        assert r.obter(go).estado is Estado.ABERTO
        assert r.obter(sp).estado is Estado.FECHADO

    async def test_municipios_diferentes_nao_se_afetam(self) -> None:
        r = registro(limite=1)
        with pytest.raises(ConnectionError):
            await executar(r, chave_municipio("5200258", "emitir", ambiente="2"), falha_transitoria)
        assert r.obter(chave_municipio("3550308", "emitir", ambiente="2")).estado is Estado.FECHADO

    async def test_sefaz_e_municipio_sao_circuitos_distintos(self) -> None:
        r = registro(limite=1)
        with pytest.raises(ConnectionError):
            await executar(
                r, chave_sefaz("GO", "autorizacao", ambiente="2", modelo="55"), falha_transitoria
            )
        assert r.obter(chave_municipio("5200258", "emitir", ambiente="2")).estado is Estado.FECHADO


class TestObservabilidade:
    async def test_estados_para_metrica(self) -> None:
        r = registro(limite=1)
        with pytest.raises(ConnectionError):
            await executar(
                r, chave_sefaz("GO", "autorizacao", ambiente="2", modelo="55"), falha_transitoria
            )
        estados = r.estados()
        assert estados[chave_sefaz("GO", "autorizacao", ambiente="2", modelo="55")] == Estado.ABERTO

    def test_resetar_por_chave(self) -> None:
        r = registro()
        r.obter("x")
        r.resetar("x")
        assert r.estados()["x"] == Estado.FECHADO


class TestRegistroPadrao:
    def test_e_singleton_do_processo(self) -> None:
        # Um registro por chamada nunca abriria circuito: cada requisicao comecaria
        # com zero falhas. O singleton e o que faz o estado acumular entre requisicoes.
        from app.nfse.resiliencia import registro_padrao as a
        from app.nfse.resiliencia import registro_padrao as b

        assert a is b

    async def test_estado_persiste_entre_acessos(self) -> None:
        from app.nfse.resiliencia import registro_padrao

        registro_padrao.resetar()
        chave = chave_sefaz("MT", "autorizacao", ambiente="2", modelo="55")
        with pytest.raises(ConnectionError):
            await executar(registro_padrao, chave, falha_transitoria)
        if registro_padrao.obter(chave).limite_falhas == 1:
            assert registro_padrao.estados()[chave] == Estado.ABERTO
        registro_padrao.resetar()


UM_DONO, OUTRO_DONO = uuid.uuid4(), uuid.uuid4()


class TestCircuitoDaEmpresa:
    """O circuito comum fala do serviço; o da empresa, do que só ela provoca."""

    chave = chave_sefaz("GO", "autorizacao", ambiente="2", modelo="55")

    async def falhar(
        self, r: RegistroCircuitos, empresa, dono, erro: Exception | None = None, *, autor="dono"
    ):
        async def acao() -> str:
            raise erro or ConnectionError("sem resposta")

        quem = dono if autor == "dono" else autor
        with contexto.usando(quem, empresa, dono), pytest.raises((ConnectionError, CircuitoAberto)):
            await executar(r, self.chave, acao, erros_transitorios=(ConnectionError,))

    async def para_todos(self, *falhas: tuple[object, object]) -> bool:
        """Cada falha é (dono da empresa, quem agiu), sempre numa empresa nova. O circuito comum abriu?"""
        r = registro(limite=5)
        for dono, autor in falhas:
            await self.falhar(r, uuid.uuid4(), dono, autor=autor)
        return r.estados() == {self.chave: Estado.ABERTO}

    @pytest.mark.parametrize("vezes", [1, 4])
    async def test_vinculo_nao_faz_de_um_consumidor_dois(self, vezes: int) -> None:
        """Agindo pela própria empresa e pela de outros donos, quem age é um só."""
        b, c, d = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        assert not await self.para_todos(*[(b, b), (c, b), (d, b)] * 4 * vezes)
        assert not await self.para_todos(*[(b, b), (c, b)] * 5 * vezes)

    async def test_o_dono_responde_pelas_falhas_de_quem_ele_autorizou(self) -> None:
        dono, v1, v2, v3 = (uuid.uuid4() for _ in range(4))
        assert not await self.para_todos(*[(dono, v) for v in (dono, v1, v2, v3)] * 5)

    async def test_vinculos_cruzados_entre_tres_nao_sao_falhas_independentes(self) -> None:
        """Cada par de falhas tem alguém em comum, embora ninguém esteja em todas."""
        a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        assert not await self.para_todos(*[(a, b), (b, c), (c, a)] * 5)

    async def test_cadeia_de_vinculos_abre_so_com_as_pontas_separadas(self) -> None:
        a, b, c, d = (uuid.uuid4() for _ in range(4))
        # `b` está em quase tudo: fora dele sobra uma falha só.
        assert not await self.para_todos(*[(a, b), (b, c)] * 5, (c, d))
        assert await self.para_todos(*[(a, b)] * 3, *[(c, d)] * 2)

    async def test_o_teto_vale_para_o_dono_e_para_quem_age(self) -> None:
        a, b, c, d = (uuid.uuid4() for _ in range(4))
        for de_um in ((a, a), (a, b), (b, a)):
            assert not await self.para_todos(*[de_um] * 9, (c, d))
            assert await self.para_todos(*[de_um] * 9, (c, d), (d, c))

    async def test_queda_vista_por_clientes_independentes_abre_na_quinta(self) -> None:
        donos = [uuid.uuid4() for _ in range(5)]
        assert not await self.para_todos(*[(d, d) for d in donos[:4]])
        assert await self.para_todos(*[(d, d) for d in donos])
        assert await self.para_todos(*[(d, d) for d in donos[:2]] * 2, (donos[0], donos[0]))

    async def test_sem_autor_gravado_o_worker_nao_soma_duas_origens(self) -> None:
        """O documento antigo não diz quem o emitiu: pode ter sido o mesmo para todos os donos."""
        donos = [uuid.uuid4() for _ in range(4)]
        assert not await self.para_todos(*[(d, None) for d in donos] * 5)
        assert await self.para_todos(*[(d, None) for d in donos[:3]], *[(donos[3], donos[3])] * 2)

    async def test_empresa_sem_consumidor_responde_por_si(self) -> None:
        padrao, vinculado = CONSUMIDOR_PADRAO_ID, uuid.uuid4()
        assert await self.para_todos(*[(padrao, padrao)] * 5)
        assert not await self.para_todos(*[(padrao, vinculado)] * 9)
        assert not await self.para_todos(*[(uuid.uuid4(), padrao) for _ in range(9)])

    def test_quem_responde_por_cada_chamada(self) -> None:
        empresa, dono, autor = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        casos = {
            (None, None, None): set(),
            (autor, None, None): {autor},
            (autor, empresa, dono): {autor, dono},
            (dono, empresa, dono): {dono},
            (autor, empresa, None): {autor, empresa},
            (CONSUMIDOR_PADRAO_ID, empresa, CONSUMIDOR_PADRAO_ID): {empresa},
        }
        for (quem, tenant, do_tenant), esperado in casos.items():
            with contexto.usando(quem, tenant, do_tenant):
                assert responsaveis() == esperado

    async def test_reabrir_pede_falhas_sem_responsavel_em_comum(self) -> None:
        a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        r = registro(limite=5)
        comum = r.obter(self.chave)
        for _ in range(5):
            comum.registrar_falha()
        comum._aberto_em -= comum.espera_s
        for dono, autor in [(a, a), (b, a), (c, a)] * 3:
            await self.falhar(r, uuid.uuid4(), dono, autor=autor)
        assert comum.estado is Estado.MEIO_ABERTO
        await self.falhar(r, uuid.uuid4(), b)
        assert comum.estado is Estado.ABERTO

    async def test_empresa_que_falha_sozinha_para_so_ela(self) -> None:
        r = registro()
        falha, atende = uuid.uuid4(), uuid.uuid4()
        for _ in range(7):
            await self.falhar(r, falha, UM_DONO)
        assert r.estado(self.chave, falha) == Estado.ABERTO
        assert r.estado(self.chave, atende) == Estado.FECHADO
        assert r.estados() == {self.chave: Estado.FECHADO}
        assert r.empresas_paradas() == {self.chave: 1}

    async def test_uma_so_empresa_ativa_tem_a_protecao_inteira(self) -> None:
        r = registro()
        unica = uuid.uuid4()
        chamadas = 0

        async def acao() -> str:
            nonlocal chamadas
            chamadas += 1
            raise ConnectionError("sem resposta")

        with contexto.usando(None, unica, UM_DONO):
            for _ in range(3):
                with pytest.raises(ConnectionError):
                    await executar(r, self.chave, acao)
            with pytest.raises(CircuitoAberto) as aberto:
                await executar(r, self.chave, acao)
        assert chamadas == 3
        assert 0 < aberto.value.retry_after_s <= 30

    async def test_donos_diferentes_provam_a_queda_para_todos(self) -> None:
        r = registro()
        await self.falhar(r, uuid.uuid4(), UM_DONO)
        await self.falhar(r, uuid.uuid4(), UM_DONO)
        await self.falhar(r, uuid.uuid4(), OUTRO_DONO)
        assert r.estado(self.chave, uuid.uuid4()) == Estado.ABERTO

    async def test_o_peso_de_cada_dono_no_comum(self) -> None:
        r = registro(limite=5)
        for _ in range(20):
            await self.falhar(r, uuid.uuid4(), UM_DONO)
        await self.falhar(r, uuid.uuid4(), OUTRO_DONO)
        assert r.estados() == {self.chave: Estado.FECHADO}
        for _ in range(20):
            await self.falhar(r, uuid.uuid4(), UM_DONO)
        assert r.estados() == {self.chave: Estado.FECHADO}
        await self.falhar(r, uuid.uuid4(), OUTRO_DONO)
        assert r.estados() == {self.chave: Estado.ABERTO}

    async def test_falha_fora_da_janela_nao_conta_no_comum(self) -> None:
        r = registro(limite=5)
        comum = r.obter(self.chave)
        agora = 1000.0
        comum._relogio = lambda: agora
        await self.falhar(r, uuid.uuid4(), OUTRO_DONO)
        agora += comum.janela_s
        for _ in range(3):
            await self.falhar(r, uuid.uuid4(), UM_DONO)
        assert comum.falhas == 4, "no limite da janela ainda conta"
        agora += 1
        await self.falhar(r, uuid.uuid4(), UM_DONO)
        assert comum.falhas == 3, "a do outro dono saiu da janela"
        await self.falhar(r, uuid.uuid4(), OUTRO_DONO)
        assert comum.estado is Estado.FECHADO
        await self.falhar(r, uuid.uuid4(), OUTRO_DONO)
        assert comum.estado is Estado.ABERTO

    async def test_empresas_do_mesmo_dono_contam_como_uma_origem(self) -> None:
        r = registro()
        for _ in range(9):
            await self.falhar(r, uuid.uuid4(), UM_DONO)
        assert r.estados() == {self.chave: Estado.FECHADO}

    async def test_falha_da_empresa_nunca_conta_no_comum(self) -> None:
        """Nem com origens diferentes, nem embrulhada pela retentativa."""

        class Recusa(ConnectionError, FalhaDaEmpresa):
            pass

        r = registro()
        embrulhada = ConnectionError("esgotou as tentativas")
        embrulhada.__cause__ = Recusa("certificado recusado")
        for erro in (Recusa("certificado recusado"), embrulhada):
            for dono in (UM_DONO, OUTRO_DONO):
                empresa = uuid.uuid4()
                for _ in range(3):
                    await self.falhar(r, empresa, dono, erro)
                assert r.estado(self.chave, empresa) == Estado.ABERTO
        assert r.estados() == {self.chave: Estado.FECHADO}

    async def test_reabrir_tambem_pede_origens_diferentes(self) -> None:
        r = registro()
        for dono in (UM_DONO, OUTRO_DONO, UM_DONO):
            await self.falhar(r, uuid.uuid4(), dono)
        comum = r.obter(self.chave)
        assert comum.estado is Estado.ABERTO
        comum._aberto_em -= comum.espera_s
        assert comum.estado is Estado.MEIO_ABERTO
        await self.falhar(r, uuid.uuid4(), UM_DONO)
        assert comum.estado is Estado.MEIO_ABERTO
        await self.falhar(r, uuid.uuid4(), OUTRO_DONO)
        assert comum.estado is Estado.ABERTO

    async def test_reabrir_nao_conta_a_falha_que_saiu_da_janela(self) -> None:
        r = registro()
        comum = r.obter(self.chave)
        agora = 1000.0
        comum._relogio = lambda: agora
        for _ in range(3):
            comum.registrar_falha()
        agora += comum.espera_s
        await self.falhar(r, uuid.uuid4(), OUTRO_DONO)
        agora += comum.janela_s + 1
        await self.falhar(r, uuid.uuid4(), UM_DONO)
        assert comum.estado is Estado.MEIO_ABERTO

    async def test_falha_sem_origem_soma_com_a_de_uma_empresa(self) -> None:
        r = registro()
        comum = r.obter(self.chave)
        comum.registrar_falha()
        comum.registrar_falha()
        await self.falhar(r, uuid.uuid4(), UM_DONO)
        assert comum.estado is Estado.ABERTO

    async def test_falha_sem_origem_de_antes_da_espera_nao_ajuda_a_reabrir(self) -> None:
        r = registro()
        comum = r.obter(self.chave)
        for _ in range(3):
            comum.registrar_falha()
        comum._aberto_em -= comum.espera_s
        assert comum.estado is Estado.MEIO_ABERTO
        await self.falhar(r, uuid.uuid4(), UM_DONO)
        assert comum.estado is Estado.MEIO_ABERTO

    async def test_sucesso_zera_a_empresa_e_as_origens(self) -> None:
        r = registro()
        empresa = uuid.uuid4()

        async def ok() -> str:
            return "autorizada"

        await self.falhar(r, empresa, UM_DONO)
        await self.falhar(r, empresa, UM_DONO)
        with contexto.usando(None, empresa, UM_DONO):
            assert await executar(r, self.chave, ok) == "autorizada"
        for _ in range(2):
            await self.falhar(r, empresa, OUTRO_DONO)
        assert r.estado(self.chave, empresa) == Estado.FECHADO
        await self.falhar(r, empresa, OUTRO_DONO)
        assert r.estados() == {self.chave: Estado.FECHADO}

    async def test_a_espera_e_a_maior_das_duas(self) -> None:
        r = registro(limite=1)
        empresa = uuid.uuid4()
        await self.falhar(r, empresa, UM_DONO)
        r.obter(self.chave).registrar_falha()
        r.obter(self.chave)._aberto_em -= 20
        assert r.espera_s(self.chave, uuid.uuid4()) == pytest.approx(10, abs=1)
        assert r.espera_s(self.chave, empresa) == pytest.approx(30, abs=1)

    async def test_resetar_solta_so_a_chave_pedida(self) -> None:
        r = registro(limite=1)
        empresa = uuid.uuid4()
        outra = chave_sefaz("SP", "autorizacao", ambiente="2", modelo="55")
        for chave in (self.chave, outra):
            r.registrar_falha(chave, empresa, frozenset({UM_DONO}), ConnectionError())
        r.resetar(self.chave)
        assert r.estado(self.chave, empresa) == Estado.FECHADO
        assert r.estado(outra, empresa) == Estado.ABERTO
        r.resetar()
        assert r.estado(outra, empresa) == Estado.FECHADO

    async def test_o_observador_recebe_o_estado_que_a_empresa_encontra(self) -> None:
        r = registro(limite=1)
        vistos: list[tuple[str, str, bool]] = []

        async def ver(_chave: str, antes: str, depois: str, sucesso: bool) -> None:
            vistos.append((antes, depois, sucesso))

        r.observador = ver
        await self.falhar(r, uuid.uuid4(), UM_DONO)
        assert vistos == [("fechado", "aberto", False)]
